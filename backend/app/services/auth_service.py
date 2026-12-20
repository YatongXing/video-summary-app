"""Session, CSRF, multi-account switcher, and authentication service."""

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
ACCOUNTS_COOKIE_NAME = "vsa_accounts"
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
        secure=get_settings().auth_cookie_secure,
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
        secure=get_settings().auth_cookie_secure,
        path="/",
    )


def load_valid_account_sessions(connection, tokens: list[str]) -> list[tuple[str, dict]]:
    if not tokens:
        return []
    hashes = [security.subject_digest(token) for token in tokens]
    rows = connection.execute(
        """SELECT s.id AS session_id, s.token_hash, u.id, u.email_normalized, u.username,
                  u.role, u.theme_preference, u.language_preference
           FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ANY(%s) AND s.revoked_at IS NULL
             AND s.expires_at > clock_timestamp() AND u.disabled_at IS NULL""",
        (hashes,),
    ).fetchall()
    by_hash = {row["token_hash"]: row for row in rows}
    valid: list[tuple[str, dict]] = []
    seen_users: set[UUID] = set()
    for token in tokens:
        row = by_hash.get(security.subject_digest(token))
        if row is None or row["id"] in seen_users:
            continue
        seen_users.add(row["id"])
        valid.append((token, row))
    return valid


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


def issue_session(
    connection,
    user_id,
    request: Request,
    response: Response,
    *,
    add_account: bool = False,
) -> str | None:
    settings = get_settings()
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=settings.auth_session_seconds)
    if add_account:
        valid_sessions = load_valid_account_sessions(connection, parse_account_tokens(request))
        other_sessions = [(t, r) for t, r in valid_sessions if r["id"] != user_id]
        if len(other_sessions) >= settings.max_signed_in_accounts:
            return None
        for same_token, _ in [item for item in valid_sessions if item[1]["id"] == user_id]:
            connection.execute(
                "UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL",
                (security.subject_digest(same_token),),
            )
        next_tokens = [token] + [t for t, _ in other_sessions]
    else:
        old = request.cookies.get(COOKIE_NAME)
        if old:
            connection.execute(
                "UPDATE sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL",
                (security.subject_digest(old),),
            )
        next_tokens = [token]
    connection.execute(
        "INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (%s, %s, %s)",
        (user_id, security.subject_digest(token), expires),
    )
    set_session_cookie(response, token)
    set_accounts_cookie(response, next_tokens)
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
    add_account: bool = False,
) -> dict:
    security.check_origin(request)
    settings = get_settings()
    display_name = security.normalize_username(username, fallback_email=email)
    keys = limit_keys(request, register=True)
    with database.connect() as connection:
        if add_account:
            existing_sessions = load_valid_account_sessions(connection, parse_account_tokens(request))
            if len(existing_sessions) >= settings.max_signed_in_accounts:
                raise ConflictError("MAX_ACCOUNTS_REACHED", f"Maximum {settings.max_signed_in_accounts} signed-in accounts reached")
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
        csrf = issue_session(connection, row["id"], request, response, add_account=add_account)
        if csrf is None:
            raise ConflictError("MAX_ACCOUNTS_REACHED", f"Maximum {settings.max_signed_in_accounts} signed-in accounts reached")
    return {"user": user_json(row), "csrf_token": csrf}


def login_user(
    request: Request,
    response: Response,
    *,
    email: str,
    password: str,
    add_account: bool = False,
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
        csrf = issue_session(connection, row["id"], request, response, add_account=add_account)
        if csrf is None:
            raise ConflictError("MAX_ACCOUNTS_REACHED", f"Maximum {settings.max_signed_in_accounts} signed-in accounts reached")
    return {"user": user_json(row), "csrf_token": csrf}


def list_accounts(request: Request, response: Response) -> dict:
    raw_tokens = parse_account_tokens(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    with database.connect() as connection:
        valid_sessions = load_valid_account_sessions(connection, raw_tokens)
    valid_tokens = [token for token, _ in valid_sessions]
    if valid_tokens != raw_tokens:
        set_accounts_cookie(response, valid_tokens)
    response.headers["Cache-Control"] = "no-store"
    return {
        "accounts": [{**user_json(row), "active": (token == active_token)} for token, row in valid_sessions],
        "accounts_csrf_token": security.accounts_csrf_token(valid_tokens),
    }


def switch_account(request: Request, response: Response, user_id: UUID) -> dict:
    security.check_origin(request)
    raw_tokens = parse_account_tokens(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    with database.connect() as connection:
        valid_sessions = load_valid_account_sessions(connection, raw_tokens)
    valid_tokens = [token for token, _ in valid_sessions]
    supplied = request.headers.get("x-csrf-token", "")
    valid_csrf = (
        (valid_tokens and hmac.compare_digest(supplied.encode(), security.accounts_csrf_token(valid_tokens).encode()))
        or (active_token and hmac.compare_digest(supplied.encode(), security.csrf_token(active_token).encode()))
    )
    if not valid_csrf:
        raise AuthError("CSRF_REQUIRED", "CSRF token required", status=403)
    target = next(((token, row) for token, row in valid_sessions if row["id"] == user_id), None)
    if target is None:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
    target_token, target_row = target
    set_session_cookie(response, target_token)
    set_accounts_cookie(response, valid_tokens)
    response.headers["Cache-Control"] = "no-store"
    return {"user": user_json(target_row), "csrf_token": security.csrf_token(target_token)}


def logout_account(request: Request, response: Response, target_user_id: UUID | None = None) -> None:
    security.check_origin(request)
    raw_tokens = parse_account_tokens(request)
    active_token = request.cookies.get(COOKIE_NAME, "")
    with database.connect() as connection:
        valid_sessions = load_valid_account_sessions(connection, raw_tokens)
        valid_tokens = [token for token, _ in valid_sessions]
        supplied = request.headers.get("x-csrf-token", "")
        valid_csrf = (
            (active_token and hmac.compare_digest(supplied.encode(), security.csrf_token(active_token).encode()))
            or (valid_tokens and hmac.compare_digest(supplied.encode(), security.accounts_csrf_token(valid_tokens).encode()))
        )
        if not valid_csrf:
            raise AuthError("CSRF_REQUIRED", "CSRF token required", status=403)
        if target_user_id is not None:
            target = next(((t, r) for t, r in valid_sessions if r["id"] == target_user_id), None)
        else:
            target = next(((t, r) for t, r in valid_sessions if t == active_token), None)
        if target is None:
            raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
        target_token, target_row = target
        connection.execute(
            "UPDATE sessions SET revoked_at=now() WHERE id=%s AND revoked_at IS NULL",
            (target_row["session_id"],),
        )
    remaining = [token for token, row in valid_sessions if row["id"] != target_row["id"]]
    set_accounts_cookie(response, remaining)
    if target_token == active_token:
        response.delete_cookie(COOKIE_NAME, path="/")
