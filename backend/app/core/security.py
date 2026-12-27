"""Password hashing, CSRF tokens, input normalization, origin checks, and PG rate limiting."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import math
import re
import secrets

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import AppError

VALID_THEMES = ("system", "light", "gray", "black")
VALID_LANGUAGES = ("zh", "en")


def normalize_email(value: str) -> str:
    cleaned = value.strip().lower()
    if not cleaned.isprintable() or len(cleaned) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", cleaned):
        raise ValueError("Invalid email")
    return cleaned


def normalize_username(value: str | None, *, fallback_email: str | None = None) -> str:
    cleaned = value.strip() if value is not None else ""
    if not cleaned:
        if fallback_email is not None:
            candidate = fallback_email.split("@", 1)[0].strip()[:32]
            return candidate if candidate and candidate.isprintable() else "user"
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


def subject_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def csrf_token(session_token: str) -> str:
    return subject_digest("csrf:" + session_token)


def client_ip(request: Request) -> str:
    """Resolve client IP from trusted proxy headers only when ORIGIN_PROXY_SECRET matches."""
    secret = get_settings().origin_proxy_secret
    supplied = request.headers.get("x-origin-proxy-secret", "")
    if secret and hmac.compare_digest(supplied.encode("utf-8"), secret.encode("utf-8")):
        # Prefer outer X-Real-IP / X-Forwarded-For written by edge proxy over second-hop overwritten CF-Connecting-IP.
        for header_name in ("x-real-ip", "x-forwarded-for", "cf-connecting-ip"):
            raw = request.headers.get(header_name, "")
            if not raw:
                continue
            candidate = raw.split(",", 1)[0].strip()
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                continue
    return request.client.host if request.client else "unknown"


def check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        return
    allowed = get_settings().auth_allowed_origins
    if origin not in allowed:
        raise AppError("ORIGIN_REJECTED", "Origin rejected", status=403)


def acquire_limit_locks(connection, keys) -> None:
    for scope, subject, _ in sorted(keys):
        lock = int.from_bytes(hashlib.sha256((scope + subject).encode()).digest()[:8], "big", signed=True)
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (lock,))
        connection.execute(
            "INSERT INTO auth_limits (scope, subject_hash) VALUES (%s, %s) "
            "ON CONFLICT (scope, subject_hash) DO UPDATE SET scope = EXCLUDED.scope",
            (scope, subject),
        )


def check_sliding_block_limits(connection, keys, *, window_seconds: int) -> bool:
    acquire_limit_locks(connection, keys)
    now = datetime.now(timezone.utc)
    window = timedelta(seconds=window_seconds)
    for scope, subject, _ in keys:
        row = connection.execute(
            "SELECT * FROM auth_limits WHERE scope=%s AND subject_hash=%s FOR UPDATE",
            (scope, subject),
        ).fetchone()
        if row["blocked_until"] and row["blocked_until"] > now:
            return False
        if row["window_started_at"] + window <= now or row["blocked_until"]:
            connection.execute(
                "UPDATE auth_limits SET window_started_at=%s, failure_count=0, blocked_until=NULL "
                "WHERE scope=%s AND subject_hash=%s",
                (now, scope, subject),
            )
    return True


def record_sliding_failure(connection, keys, *, block_seconds: int) -> None:
    for scope, subject, limit in keys:
        connection.execute(
            """UPDATE auth_limits
            SET failure_count = failure_count + 1,
                blocked_until = CASE
                    WHEN failure_count + 1 >= %s THEN now() + (%s * interval '1 second')
                    ELSE NULL
                END
            WHERE scope = %s AND subject_hash = %s""",
            (limit, block_seconds, scope, subject),
        )


def enforce_fixed_window_rate(connection, keys, *, window_seconds: int = 60) -> int:
    acquire_limit_locks(connection, keys)
    wait = 0
    window = timedelta(seconds=window_seconds)
    for scope, subject, maximum in sorted(keys):
        row = connection.execute(
            "SELECT *, clock_timestamp() AS at FROM auth_limits WHERE scope=%s AND subject_hash=%s FOR UPDATE",
            (scope, subject),
        ).fetchone()
        if row["window_started_at"] + window <= row["at"]:
            connection.execute(
                "UPDATE auth_limits SET failure_count=1, window_started_at=clock_timestamp(), blocked_until=NULL "
                "WHERE scope=%s AND subject_hash=%s",
                (scope, subject),
            )
        elif row["failure_count"] >= maximum:
            wait = max(wait, math.ceil((row["window_started_at"] + window - row["at"]).total_seconds()))
        else:
            connection.execute(
                "UPDATE auth_limits SET failure_count=failure_count+1 WHERE scope=%s AND subject_hash=%s",
                (scope, subject),
            )
    return wait
