"""Server-side identity, sessions, and CSRF authentication boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import os
import re
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import database, maintenance, rate_limit
from app.tasks import USER_CREDIT_LIMIT

router = APIRouter()
COOKIE_NAME = "vsa_session"


def connect():
    return database.connect()


def setting(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise RuntimeError("Authentication settings must be positive")
    return value


VALID_THEMES = ("system", "light", "gray", "black")


def normalize_email(value: str) -> str:
    value = value.strip().lower()
    if not value.isprintable() or len(value) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
        raise ValueError("Invalid email")
    return value


def normalize_username(value: str | None, *, fallback_email: str | None = None) -> str:
    cleaned = value.strip() if value is not None else ""
    if not cleaned:
        if fallback_email is not None:
            cleaned = fallback_email.split("@", 1)[0].strip()[:32]
            if cleaned and cleaned.isprintable():
                return cleaned
            return "user"
        raise ValueError("Invalid username")
    if len(cleaned) > 32 or not cleaned.isprintable() or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Invalid username")
    return cleaned


def normalize_theme(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned not in VALID_THEMES:
        raise ValueError("Invalid theme")
    return cleaned


def password_hash(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest_bytes = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=3, maxmem=64 * 1024 * 1024)
    return f"scrypt$32768$8$3${salt.hex()}${digest_bytes.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, n, r, p, salt, expected = stored.split("$")
        if (algorithm, n, r, p) != ("scrypt", "32768", "8", "3"):
            return False
        actual = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(actual.hex(), expected)
    except (ValueError, TypeError):
        return False


def digest(value: str) -> str:
    return rate_limit.subject_digest(value)


def csrf_token(token: str) -> str:
    return digest("csrf:" + token)


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value):
        return normalize_email(value)


class Registration(Credentials):
    password: str = Field(min_length=8, max_length=128)
    username: str | None = Field(default=None, max_length=64)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value):
        if value is None or not value.strip():
            return None
        return normalize_username(value)


@dataclass(frozen=True)
class Principal:
    id: UUID
    email: str
    username: str
    role: str
    theme_preference: str
    session_id: UUID


def user_json(user):
    return {
        "id": str(user["id"]),
        "email": user["email_normalized"],
        "username": user["username"],
        "role": user["role"],
        "theme_preference": user["theme_preference"],
    }


def check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    allowed = os.getenv(
        "AUTH_ALLOWED_ORIGINS",
        "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:8000,http://localhost:8000",
    ).split(",")
    if origin is not None and origin not in [x.strip() for x in allowed]:
        raise HTTPException(403, "Origin rejected")


def current_user(request: Request) -> Principal:
    maintenance.ensure_open()
    token = request.cookies.get(COOKIE_NAME, "")
    if not token or len(token) > 128:
        raise HTTPException(401, "Login required")
    with connect() as connection:
        row = connection.execute(
            """SELECT u.id, u.email_normalized, u.username, u.role, u.theme_preference, s.id AS session_id
            FROM sessions s JOIN users u ON u.id=s.user_id
            WHERE s.token_hash=%s AND s.revoked_at IS NULL
            AND s.expires_at>clock_timestamp() AND u.disabled_at IS NULL""",
            (digest(token),),
        ).fetchone()
        maintenance.ensure_open()
    if row is None:
        raise HTTPException(401, "Login required")
    return Principal(
        row["id"],
        row["email_normalized"],
        row["username"],
        row["role"],
        row["theme_preference"],
        row["session_id"],
    )


def mutation_user(request: Request, user: Principal = Depends(current_user)) -> Principal:
    maintenance.ensure_open()
    check_origin(request)
    supplied = request.headers.get("x-csrf-token", "")
    if not hmac.compare_digest(supplied.encode(), csrf_token(request.cookies.get(COOKIE_NAME, "")).encode()):
        raise HTTPException(403, "CSRF token required")
    return user


def limit_keys(request, email=None, register=False):
    source = request.client.host if request.client else "unknown"
    if register:
        return [("register_source", digest(source), setting("AUTH_REGISTER_SOURCE_LIMIT", 20))]
    return [
        ("login_account", digest(email), setting("AUTH_ACCOUNT_LIMIT", 5)),
        ("login_source", digest(source), setting("AUTH_SOURCE_LIMIT", 20)),
    ]


def prepare_limits(connection, keys):
    return rate_limit.check_sliding_block_limits(connection, keys, window_seconds=setting("AUTH_WINDOW_SECONDS", 900))


def record_limit(connection, keys):
    rate_limit.record_sliding_failure(connection, keys, block_seconds=setting("AUTH_BLOCK_SECONDS", 900))


def issue_session(connection, user_id, request: Request, response: Response) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=setting("AUTH_SESSION_SECONDS", 28800))
    old = request.cookies.get(COOKIE_NAME)
    if old:
        connection.execute("UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL", (digest(old),))
    connection.execute("INSERT INTO sessions(user_id,token_hash,expires_at) VALUES (%s,%s,%s)", (user_id, digest(token), expires))
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("AUTH_COOKIE_SECURE", "false").lower() == "true",
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return csrf_token(token)


@router.post("/auth/register", status_code=201)
def register(data: Registration, request: Request, response: Response):
    maintenance.ensure_open()
    check_origin(request)
    username = normalize_username(data.username, fallback_email=data.email)
    keys = limit_keys(request, register=True)
    with connect() as connection:
        if not prepare_limits(connection, keys):
            maintenance.ensure_open()
            return JSONResponse({"detail": "Please try again later"}, status_code=429)
        record_limit(connection, keys)
        hashed = password_hash(data.password)
        row = connection.execute(
            """INSERT INTO users(email_normalized,username,password_hash,credits_available) VALUES (%s,%s,%s,%s)
            ON CONFLICT (email_normalized) DO NOTHING RETURNING id,email_normalized,username,role,theme_preference""",
            (data.email, username, hashed, USER_CREDIT_LIMIT),
        ).fetchone()
        if row is None:
            maintenance.ensure_open()
            return JSONResponse({"detail": "Registration unavailable"}, status_code=409)
        csrf = issue_session(connection, row["id"], request, response)
        maintenance.ensure_open()
    return {"user": user_json(row), "csrf_token": csrf}


@router.post("/auth/login")
def login(data: Credentials, request: Request, response: Response):
    maintenance.ensure_open()
    check_origin(request)
    keys = limit_keys(request, data.email)
    with connect() as connection:
        if not prepare_limits(connection, keys):
            maintenance.ensure_open()
            return JSONResponse({"detail": "Please try again later"}, status_code=429)
        row = connection.execute("SELECT * FROM users WHERE email_normalized=%s FOR UPDATE", (data.email,)).fetchone()
        if row is None:
            # Equivalent password work avoids an obvious missing-account fast path.
            verify_password(data.password, _DUMMY_HASH)
        valid = row is not None and verify_password(data.password, row["password_hash"])
        if not valid or row["disabled_at"] is not None:
            record_limit(connection, keys)
            maintenance.ensure_open()
            return JSONResponse({"detail": "Email or password incorrect"}, status_code=401)
        connection.execute(
            "UPDATE auth_limits SET failure_count=0,blocked_until=NULL,window_started_at=now() WHERE scope=%s AND subject_hash=%s",
            ("login_account", digest(data.email)),
        )
        csrf = issue_session(connection, row["id"], request, response)
        maintenance.ensure_open()
    return {"user": user_json(row), "csrf_token": csrf}


@router.get("/auth/me")
def me(request: Request, response: Response, user: Principal = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {
        "user": {
            "id": str(user.id),
            "email": user.email,
            "username": user.username,
            "role": user.role,
            "theme_preference": user.theme_preference,
        },
        "csrf_token": csrf_token(request.cookies[COOKIE_NAME]),
    }


@router.post("/auth/logout", status_code=204)
def logout(response: Response, user: Principal = Depends(mutation_user)):
    maintenance.ensure_open()
    with connect() as connection:
        connection.execute("UPDATE sessions SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL", (user.session_id,))
        maintenance.ensure_open()
    response.delete_cookie(COOKIE_NAME, path="/")


_DUMMY_HASH = password_hash("synthetic-missing-account-password")
