"""Standard single-session cookie authentication, CSRF, and rate-limit service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hmac
import secrets
from uuid import UUID

from fastapi import Depends, Request, Response

from app.core import database, security
from app.core.config import get_settings
from app.core.errors import AuthError, ConflictError, RateLimitError

COOKIE_NAME = "vsa_session"
_DUMMY_HASH = security.password_hash("dummy-missing-account-password")


@dataclass(frozen=True)
class Principal:
    id: UUID
    email: str
    username: str
    role: str
    theme_preference: str
    language_preference: str
    session_id: UUID


def user_json(user: dict) -> dict:
    return {
        "id": str(user["id"]),
        "email": user["email_normalized"],
        "username": user["username"],
        "role": user["role"],
        "theme_preference": user["theme_preference"],
        "language_preference": user["language_preference"],
    }


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        httponly=True,
        samesite="strict",
        secure=get_settings().auth_cookie_secure,
        path="/",
    )


def limit_keys(request: Request, email: str | None = None, *, register: bool = False):
    settings = get_settings()
    source = request.client.host if request.client else "unknown"
    if register:
        return [("register_source", security.subject_digest(source), settings.auth_register_source_limit)]
    return [
        ("login_account", security.subject_digest(email or ""), settings.auth_account_limit),
        ("login_source", security.subject_digest(source), settings.auth_source_limit),
    ]


def current_user(request: Request) -> Principal:
    token = request.cookies.get(COOKIE_NAME, "")
    if not token or len(token) > 128:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
    with database.connect() as connection:
        row = connection.execute(
            """SELECT u.id, u.email_normalized, u.username, u.role, u.theme_preference,
                      u.language_preference, s.id AS session_id
               FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token_hash = %s AND s.revoked_at IS NULL
                 AND s.expires_at > clock_timestamp() AND u.disabled_at IS NULL""",
            (security.subject_digest(token),),
        ).fetchone()
    if row is None:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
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
    security.check_origin(request)
    supplied = request.headers.get("x-csrf-token", "")
    expected = security.csrf_token(request.cookies.get(COOKIE_NAME, ""))
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise AuthError("CSRF_REQUIRED", "CSRF token required", status=403)
    return user


def issue_session(connection, user_id, request: Request, response: Response) -> str:
    settings = get_settings()
    old = request.cookies.get(COOKIE_NAME)
    if old:
        connection.execute(
            "UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL",
            (security.subject_digest(old),),
        )
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=settings.auth_session_seconds)
    connection.execute(
        "INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (%s, %s, %s)",
        (user_id, security.subject_digest(token), expires),
    )
    set_session_cookie(response, token)
    response.headers["Cache-Control"] = "no-store"
    return security.csrf_token(token)


def register_user(
    request: Request,
    response: Response,
    *,
    email: str,
    password: str,
    username: str | None = None,
    language_preference: str | None = None,
) -> dict:
    security.check_origin(request)
    settings = get_settings()
    display_name = security.normalize_username(username, fallback_email=email)
    keys = limit_keys(request, register=True)
    with database.connect() as connection:
        if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
            raise RateLimitError("RATE_LIMITED", "Please try again later")
        security.record_sliding_failure(connection, keys, block_seconds=settings.auth_block_seconds)
        hashed = security.password_hash(password)
        lang = language_preference or "zh"
        row = connection.execute(
            """INSERT INTO users (email_normalized, username, password_hash, credits_available, language_preference)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT (email_normalized) DO NOTHING
               RETURNING id, email_normalized, username, role, theme_preference, language_preference""",
            (email, display_name, hashed, settings.user_credit_limit, lang),
        ).fetchone()
        if row is None:
            raise ConflictError("REGISTRATION_UNAVAILABLE", "Registration unavailable")
        csrf = issue_session(connection, row["id"], request, response)
    return {"user": user_json(row), "csrf_token": csrf}


def login_user(
    request: Request,
    response: Response,
    *,
    email: str,
    password: str,
) -> dict:
    security.check_origin(request)
    settings = get_settings()
    keys = limit_keys(request, email)
    with database.connect() as connection:
        if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
            raise RateLimitError("RATE_LIMITED", "Please try again later")
        row = connection.execute("SELECT * FROM users WHERE email_normalized=%s FOR UPDATE", (email,)).fetchone()
        if row is None:
            security.verify_password(password, _DUMMY_HASH)
        valid = row is not None and security.verify_password(password, row["password_hash"])
        if not valid or row["disabled_at"] is not None:
            security.record_sliding_failure(connection, keys, block_seconds=settings.auth_block_seconds)
            connection.commit()
            raise AuthError("INVALID_CREDENTIALS", "Email or password incorrect", status=401)
        connection.execute(
            "UPDATE auth_limits SET failure_count=0, blocked_until=NULL, window_started_at=now() "
            "WHERE scope=%s AND subject_hash=%s",
            ("login_account", security.subject_digest(email)),
        )
        csrf = issue_session(connection, row["id"], request, response)
    return {"user": user_json(row), "csrf_token": csrf}


def logout_account(request: Request, response: Response) -> None:
    security.check_origin(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    if not active_token or len(active_token) > 128:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
    supplied = request.headers.get("x-csrf-token", "")
    if not hmac.compare_digest(supplied.encode(), security.csrf_token(active_token).encode()):
        raise AuthError("CSRF_REQUIRED", "CSRF token required", status=403)
    with database.connect() as connection:
        updated = connection.execute(
            "UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL RETURNING id",
            (security.subject_digest(active_token),),
        ).fetchone()
    if updated is None:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
    response.delete_cookie(COOKIE_NAME, path="/")
