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

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import database, maintenance, rate_limit
from app.tasks import USER_CREDIT_LIMIT

router = APIRouter()
COOKIE_NAME = "vsa_session"
ACCOUNTS_COOKIE_NAME = "vsa_accounts"
MAX_SIGNED_IN_ACCOUNTS = 3


def connect():
    return database.connect()


def setting(name: str, default: int) -> int:
    value = int(os.getenv(name, str(default)))
    if value <= 0:
        raise RuntimeError("Authentication settings must be positive")
    return value


VALID_THEMES = ("system", "light", "gray", "black")
VALID_LANGUAGES = ("zh", "en")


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


def normalize_language(value: str) -> str:
    cleaned = value.strip().lower()
    if cleaned not in VALID_LANGUAGES:
        raise ValueError("Invalid language")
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


def accounts_csrf_token(tokens: list[str]) -> str:
    return digest("accounts_csrf:" + ".".join(sorted(tokens))) if tokens else ""


def parse_account_tokens(request: Request) -> list[str]:
    raw = request.cookies.get(ACCOUNTS_COOKIE_NAME, "")
    tokens: list[str] = []
    seen: set[str] = set()
    for part in raw.split("."):
        if part and len(part) <= 128 and part not in seen:
            tokens.append(part)
            seen.add(part)
    active = request.cookies.get(COOKIE_NAME, "")
    if active and len(active) <= 128 and active not in seen:
        tokens.append(active)
    return tokens


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("AUTH_COOKIE_SECURE", "false").lower() == "true",
        path="/",
    )


def set_accounts_cookie(response: Response, tokens: list[str]) -> None:
    if not tokens:
        response.delete_cookie(ACCOUNTS_COOKIE_NAME, path="/")
        return
    response.set_cookie(
        ACCOUNTS_COOKIE_NAME,
        ".".join(tokens),
        httponly=True,
        samesite="strict",
        secure=os.getenv("AUTH_COOKIE_SECURE", "false").lower() == "true",
        path="/",
    )


def load_valid_account_sessions(connection, tokens: list[str]) -> list[tuple[str, dict]]:
    if not tokens:
        return []
    hashes = [digest(token) for token in tokens]
    rows = connection.execute(
        """SELECT s.id AS session_id, s.token_hash, u.id, u.email_normalized, u.username, u.role, u.theme_preference, u.language_preference
        FROM sessions s JOIN users u ON u.id=s.user_id
        WHERE s.token_hash = ANY(%s) AND s.revoked_at IS NULL
        AND s.expires_at > clock_timestamp() AND u.disabled_at IS NULL""",
        (hashes,),
    ).fetchall()
    by_hash = {row["token_hash"]: row for row in rows}
    valid: list[tuple[str, dict]] = []
    seen_users: set[UUID] = set()
    for token in tokens:
        row = by_hash.get(digest(token))
        if row is None or row["id"] in seen_users:
            continue
        seen_users.add(row["id"])
        valid.append((token, row))
    return valid


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)
    add_account: bool = False

    @field_validator("email")
    @classmethod
    def valid_email(cls, value):
        return normalize_email(value)


class Registration(Credentials):
    password: str = Field(min_length=8, max_length=128)
    username: str | None = Field(default=None, max_length=64)
    language_preference: str | None = Field(default=None, max_length=16)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value):
        if value is None or not value.strip():
            return None
        return normalize_username(value)

    @field_validator("language_preference")
    @classmethod
    def valid_language(cls, value):
        if value is None or not value.strip():
            return None
        return normalize_language(value)


@dataclass(frozen=True)
class Principal:
    id: UUID
    email: str
    username: str
    role: str
    theme_preference: str
    language_preference: str
    session_id: UUID


def user_json(user):
    return {
        "id": str(user["id"]),
        "email": user["email_normalized"],
        "username": user["username"],
        "role": user["role"],
        "theme_preference": user["theme_preference"],
        "language_preference": user["language_preference"],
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
            """SELECT u.id, u.email_normalized, u.username, u.role, u.theme_preference, u.language_preference, s.id AS session_id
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
        row["language_preference"],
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


class SwitchAccountRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID


class LogoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID | None = None


def issue_session(
    connection,
    user_id,
    request: Request,
    response: Response,
    *,
    add_account: bool = False,
) -> str | None:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=setting("AUTH_SESSION_SECONDS", 28800))
    if add_account:
        valid_sessions = load_valid_account_sessions(connection, parse_account_tokens(request))
        other_sessions = [(t, r) for t, r in valid_sessions if r["id"] != user_id]
        if len(other_sessions) >= MAX_SIGNED_IN_ACCOUNTS:
            return None
        for same_token, _ in [item for item in valid_sessions if item[1]["id"] == user_id]:
            connection.execute(
                "UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL",
                (digest(same_token),),
            )
        next_tokens = [token] + [t for t, _ in other_sessions]
    else:
        old = request.cookies.get(COOKIE_NAME)
        if old:
            connection.execute("UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL", (digest(old),))
        next_tokens = [token]
    connection.execute("INSERT INTO sessions(user_id,token_hash,expires_at) VALUES (%s,%s,%s)", (user_id, digest(token), expires))
    set_session_cookie(response, token)
    set_accounts_cookie(response, next_tokens)
    response.headers["Cache-Control"] = "no-store"
    return csrf_token(token)


@router.post("/auth/register", status_code=201)
def register(data: Registration, request: Request, response: Response):
    maintenance.ensure_open()
    check_origin(request)
    username = normalize_username(data.username, fallback_email=data.email)
    keys = limit_keys(request, register=True)
    with connect() as connection:
        if data.add_account:
            existing_sessions = load_valid_account_sessions(connection, parse_account_tokens(request))
            if len(existing_sessions) >= MAX_SIGNED_IN_ACCOUNTS:
                maintenance.ensure_open()
                return JSONResponse(
                    {"code": "MAX_ACCOUNTS_REACHED", "detail": "Maximum 3 signed-in accounts reached"},
                    status_code=409,
                )
        if not prepare_limits(connection, keys):
            maintenance.ensure_open()
            return JSONResponse({"detail": "Please try again later"}, status_code=429)
        record_limit(connection, keys)
        hashed = password_hash(data.password)
        language_preference = data.language_preference or "zh"
        row = connection.execute(
            """INSERT INTO users(email_normalized,username,password_hash,credits_available,language_preference) VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (email_normalized) DO NOTHING RETURNING id,email_normalized,username,role,theme_preference,language_preference""",
            (data.email, username, hashed, USER_CREDIT_LIMIT, language_preference),
        ).fetchone()
        if row is None:
            maintenance.ensure_open()
            return JSONResponse({"detail": "Registration unavailable"}, status_code=409)
        csrf = issue_session(connection, row["id"], request, response, add_account=data.add_account)
        if csrf is None:
            maintenance.ensure_open()
            return JSONResponse(
                {"code": "MAX_ACCOUNTS_REACHED", "detail": "Maximum 3 signed-in accounts reached"},
                status_code=409,
            )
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
        csrf = issue_session(connection, row["id"], request, response, add_account=data.add_account)
        if csrf is None:
            maintenance.ensure_open()
            return JSONResponse(
                {"code": "MAX_ACCOUNTS_REACHED", "detail": "Maximum 3 signed-in accounts reached"},
                status_code=409,
            )
        maintenance.ensure_open()
    return {"user": user_json(row), "csrf_token": csrf}


@router.get("/auth/accounts")
def list_accounts(request: Request, response: Response):
    maintenance.ensure_open()
    raw_tokens = parse_account_tokens(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    with connect() as connection:
        valid_sessions = load_valid_account_sessions(connection, raw_tokens)
        maintenance.ensure_open()
    valid_tokens = [token for token, _ in valid_sessions]
    if valid_tokens != raw_tokens:
        set_accounts_cookie(response, valid_tokens)
    response.headers["Cache-Control"] = "no-store"
    return {
        "accounts": [{**user_json(row), "active": (token == active_token)} for token, row in valid_sessions],
        "accounts_csrf_token": accounts_csrf_token(valid_tokens),
    }


@router.post("/auth/switch")
def switch_account(data: SwitchAccountRequest, request: Request, response: Response):
    maintenance.ensure_open()
    check_origin(request)
    raw_tokens = parse_account_tokens(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    with connect() as connection:
        valid_sessions = load_valid_account_sessions(connection, raw_tokens)
        maintenance.ensure_open()
    valid_tokens = [token for token, _ in valid_sessions]
    supplied = request.headers.get("x-csrf-token", "")
    valid_csrf = (
        (valid_tokens and hmac.compare_digest(supplied.encode(), accounts_csrf_token(valid_tokens).encode()))
        or (active_token and hmac.compare_digest(supplied.encode(), csrf_token(active_token).encode()))
    )
    if not valid_csrf:
        raise HTTPException(403, "CSRF token required")
    target = next(((token, row) for token, row in valid_sessions if row["id"] == data.user_id), None)
    if target is None:
        raise HTTPException(401, "Login required")
    target_token, target_row = target
    set_session_cookie(response, target_token)
    set_accounts_cookie(response, valid_tokens)
    response.headers["Cache-Control"] = "no-store"
    return {"user": user_json(target_row), "csrf_token": csrf_token(target_token)}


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
            "language_preference": user.language_preference,
        },
        "csrf_token": csrf_token(request.cookies[COOKIE_NAME]),
    }


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response, data: LogoutRequest | None = Body(default=None)):
    maintenance.ensure_open()
    check_origin(request)
    raw_tokens = parse_account_tokens(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    with connect() as connection:
        valid_sessions = load_valid_account_sessions(connection, raw_tokens)
        valid_tokens = [token for token, _ in valid_sessions]
        supplied = request.headers.get("x-csrf-token", "")
        valid_csrf = (
            (active_token and hmac.compare_digest(supplied.encode(), csrf_token(active_token).encode()))
            or (valid_tokens and hmac.compare_digest(supplied.encode(), accounts_csrf_token(valid_tokens).encode()))
        )
        if not valid_csrf:
            raise HTTPException(403, "CSRF token required")
        if data is not None and data.user_id is not None:
            target = next(((token, row) for token, row in valid_sessions if row["id"] == data.user_id), None)
        else:
            target = next(((token, row) for token, row in valid_sessions if token == active_token), None)
        if target is None:
            raise HTTPException(401, "Login required")
        target_token, target_row = target
        connection.execute(
            "UPDATE sessions SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL",
            (target_row["session_id"],),
        )
        maintenance.ensure_open()
    remaining_tokens = [token for token, row in valid_sessions if row["id"] != target_row["id"]]
    set_accounts_cookie(response, remaining_tokens)
    if target_token == active_token:
        response.delete_cookie(COOKIE_NAME, path="/")


_DUMMY_HASH = password_hash("synthetic-missing-account-password")
