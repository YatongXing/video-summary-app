"""Standard single-session cookie authentication, CSRF, and rate-limit service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import secrets
from uuid import UUID

from fastapi import BackgroundTasks, Depends, Request, Response

from app.core import database, security
from app.core.config import get_settings
from app.core.errors import AuthError, ConflictError, RateLimitError
from app.services import email_service, turnstile_service

logger = logging.getLogger(__name__)

COOKIE_NAME = "vsa_session"
CODE_TTL_SECONDS = 900
CODE_COOLDOWN_SECONDS = 60
CODE_MAX_ATTEMPTS = 5
PURPOSE_REGISTER_VERIFY = "REGISTER_VERIFY"
PURPOSE_PASSWORD_RESET = "PASSWORD_RESET"
USER_SELECT_COLS = (
    "id, email_normalized, username, role, theme_preference, language_preference, "
    "email_verified_at, trial_credits, paid_credits"
)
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
    email_verified_at: datetime | None = None
    trial_credits: int = 0
    paid_credits: int = 0


def _iso_or_none(value) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)


def user_json(user: dict) -> dict:
    verified_at = user.get("email_verified_at")
    return {
        "id": str(user["id"]),
        "email": user["email_normalized"],
        "username": user["username"],
        "role": user["role"],
        "theme_preference": user["theme_preference"],
        "language_preference": user["language_preference"],
        "email_verified": verified_at is not None,
        "email_verified_at": _iso_or_none(verified_at),
        "trial_credits": int(user.get("trial_credits") or 0),
        "paid_credits": int(user.get("paid_credits") or 0),
    }


def principal_json(user: Principal) -> dict:
    return {
        "id": str(user.id),
        "email": user.email,
        "username": user.username,
        "role": user.role,
        "theme_preference": user.theme_preference,
        "language_preference": user.language_preference,
        "email_verified": user.email_verified_at is not None,
        "email_verified_at": _iso_or_none(user.email_verified_at),
        "trial_credits": int(user.trial_credits),
        "paid_credits": int(user.paid_credits),
    }


def generate_verification_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_verification_code(code: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hmac.new(salt, code.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"hmac-sha256${salt.hex()}${digest}"


def verify_verification_code_hash(code: str, stored: str) -> bool:
    try:
        algorithm, salt_hex, expected_hex = stored.split("$")
        if algorithm != "hmac-sha256":
            return False
        salt = bytes.fromhex(salt_hex)
        actual = hmac.new(salt, code.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(actual, expected_hex)
    except (ValueError, TypeError):
        return False


_DUMMY_CODE_HASH = hash_verification_code("000000")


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
    source = security.client_ip(request)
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
                      u.language_preference, u.email_verified_at, u.trial_credits, u.paid_credits,
                      s.id AS session_id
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
        row.get("email_verified_at"),
        int(row.get("trial_credits") or 0),
        int(row.get("paid_credits") or 0),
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


def _issue_verification_code(
    connection,
    *,
    user_id,
    email_normalized: str,
    purpose: str,
    enforce_cooldown: bool = True,
) -> str | None:
    now = datetime.now(timezone.utc)
    if enforce_cooldown:
        latest = connection.execute(
            """SELECT created_at FROM email_verification_codes
               WHERE user_id = %s AND email_normalized = %s AND purpose = %s
               ORDER BY created_at DESC
               LIMIT 1""",
            (user_id, email_normalized, purpose),
        ).fetchone()
        if latest is not None and latest["created_at"] > now - timedelta(seconds=CODE_COOLDOWN_SECONDS):
            return None

    connection.execute(
        """UPDATE email_verification_codes
           SET consumed_at = now()
           WHERE user_id = %s AND purpose = %s AND consumed_at IS NULL""",
        (user_id, purpose),
    )
    code = generate_verification_code()
    expires_at = now + timedelta(seconds=CODE_TTL_SECONDS)
    connection.execute(
        """INSERT INTO email_verification_codes (user_id, email_normalized, purpose, code_hash, expires_at)
           VALUES (%s, %s, %s, %s, %s)""",
        (user_id, email_normalized, purpose, hash_verification_code(code), expires_at),
    )
    return code


def _send_verification_email_safely(*, to_email: str, code: str, purpose: str, language: str) -> bool:
    try:
        email_service.get_email_sender().send_verification_code(
            to_email=to_email,
            code=code,
            purpose=purpose,
            language=language,
        )
        return True
    except Exception as exc:
        logger.warning("Failed to send verification email purpose=%s: %s", purpose, type(exc).__name__)
        return False


def issue_and_send_register_verification(
    *,
    user_id,
    email: str,
    language: str,
    enforce_cooldown: bool = True,
) -> bool:
    with database.connect() as connection:
        code = _issue_verification_code(
            connection,
            user_id=user_id,
            email_normalized=email,
            purpose=PURPOSE_REGISTER_VERIFY,
            enforce_cooldown=enforce_cooldown,
        )
    if code is None:
        return False
    return _send_verification_email_safely(
        to_email=email,
        code=code,
        purpose=PURPOSE_REGISTER_VERIFY,
        language=language,
    )


def _check_and_consume_code(
    connection,
    code_row: dict | None,
    supplied_code: str,
    *,
    failure_limit_keys=None,
    block_seconds: int = 900,
) -> None:
    if code_row is None:
        if failure_limit_keys:
            security.record_sliding_failure(connection, failure_limit_keys, block_seconds=block_seconds)
            connection.commit()
        raise AuthError("INVALID_CODE", "Verification code is invalid or expired", status=400)

    now = datetime.now(timezone.utc)
    if code_row["expires_at"] <= now:
        connection.execute(
            "UPDATE email_verification_codes SET consumed_at = now() WHERE id = %s AND consumed_at IS NULL",
            (code_row["id"],),
        )
        if failure_limit_keys:
            security.record_sliding_failure(connection, failure_limit_keys, block_seconds=block_seconds)
        connection.commit()
        raise AuthError("INVALID_CODE", "Verification code is invalid or expired", status=400)

    if int(code_row["attempt_count"]) >= CODE_MAX_ATTEMPTS:
        connection.execute(
            "UPDATE email_verification_codes SET consumed_at = now() WHERE id = %s AND consumed_at IS NULL",
            (code_row["id"],),
        )
        if failure_limit_keys:
            security.record_sliding_failure(connection, failure_limit_keys, block_seconds=block_seconds)
        connection.commit()
        raise AuthError("CODE_LOCKED", "Too many failed attempts; please request a new code", status=400)

    if not verify_verification_code_hash(supplied_code, code_row["code_hash"]):
        new_attempts = int(code_row["attempt_count"]) + 1
        if new_attempts >= CODE_MAX_ATTEMPTS:
            connection.execute(
                "UPDATE email_verification_codes SET attempt_count = %s, consumed_at = now() WHERE id = %s",
                (new_attempts, code_row["id"]),
            )
            if failure_limit_keys:
                security.record_sliding_failure(connection, failure_limit_keys, block_seconds=block_seconds)
            connection.commit()
            raise AuthError("CODE_LOCKED", "Too many failed attempts; please request a new code", status=400)
        connection.execute(
            "UPDATE email_verification_codes SET attempt_count = %s WHERE id = %s",
            (new_attempts, code_row["id"]),
        )
        if failure_limit_keys:
            security.record_sliding_failure(connection, failure_limit_keys, block_seconds=block_seconds)
        connection.commit()
        raise AuthError("INVALID_CODE", "Verification code is invalid or expired", status=400)

    connection.execute(
        "UPDATE email_verification_codes SET consumed_at = now() WHERE id = %s",
        (code_row["id"],),
    )


def register_user(
    request: Request,
    response: Response,
    *,
    email: str,
    password: str,
    username: str | None = None,
    language_preference: str | None = None,
    turnstile_token: str | None = None,
) -> dict:
    security.check_origin(request)
    settings = get_settings()
    resolved_ip = security.client_ip(request)
    turnstile_service.verify_turnstile(turnstile_token, remote_ip=None if resolved_ip == "unknown" else resolved_ip)
    display_name = security.normalize_username(username, fallback_email=email)
    keys = limit_keys(request, register=True)
    verification_code: str | None = None
    lang = language_preference or "zh"
    with database.connect() as connection:
        if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
            raise RateLimitError("RATE_LIMITED", "Please try again later")
        security.record_sliding_failure(connection, keys, block_seconds=settings.auth_block_seconds)
        hashed = security.password_hash(password)
        row = connection.execute(
            f"""INSERT INTO users (
                    email_normalized, username, password_hash, credits_available,
                    language_preference, email_verified_at, trial_credits, paid_credits
                )
                VALUES (%s, %s, %s, %s, %s, NULL, 0, 0)
                ON CONFLICT (email_normalized) DO NOTHING
                RETURNING {USER_SELECT_COLS}""",
            (email, display_name, hashed, settings.user_credit_limit, lang),
        ).fetchone()
        if row is None:
            connection.commit()
            raise ConflictError("REGISTRATION_UNAVAILABLE", "Registration unavailable")
        csrf = issue_session(connection, row["id"], request, response)
        if settings.email_verification_required:
            verification_code = _issue_verification_code(
                connection,
                user_id=row["id"],
                email_normalized=row["email_normalized"],
                purpose=PURPOSE_REGISTER_VERIFY,
                enforce_cooldown=False,
            )
    sent = False
    if verification_code is not None:
        sent = _send_verification_email_safely(
            to_email=row["email_normalized"],
            code=verification_code,
            purpose=PURPOSE_REGISTER_VERIFY,
            language=lang,
        )
    return {"user": user_json(row), "csrf_token": csrf, "verification_email_sent": sent}


def verify_email_code(request: Request, response: Response, user: Principal, code: str) -> dict:
    settings = get_settings()
    source = security.client_ip(request)
    keys = [
        ("verify_email_actor", security.subject_digest(str(user.id)), settings.auth_account_limit),
        ("verify_email_source", security.subject_digest(source), settings.auth_source_limit),
    ]
    with database.connect() as connection:
        if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
            raise RateLimitError("RATE_LIMITED", "Please try again later")
        user_row = connection.execute(
            f"SELECT {USER_SELECT_COLS} FROM users WHERE id = %s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if user_row is None:
            raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
        if user_row.get("email_verified_at") is not None:
            response.headers["Cache-Control"] = "no-store"
            return {"user": user_json(user_row)}

        code_row = connection.execute(
            """SELECT id, code_hash, attempt_count, expires_at
               FROM email_verification_codes
               WHERE user_id = %s AND purpose = %s AND consumed_at IS NULL
               ORDER BY created_at DESC
               LIMIT 1
               FOR UPDATE""",
            (user.id, PURPOSE_REGISTER_VERIFY),
        ).fetchone()
        _check_and_consume_code(
            connection,
            code_row,
            code,
            failure_limit_keys=keys,
            block_seconds=settings.auth_block_seconds,
        )

        grant_amount = settings.trial_credits_on_verify
        if grant_amount > 0:
            event_key = f"trial_grant:{user.id}"
            already_granted = connection.execute(
                "SELECT 1 FROM credit_ledger WHERE event_key = %s",
                (event_key,),
            ).fetchone()
            if already_granted is None:
                email_digest = security.subject_digest(user_row["email_normalized"])
                email_claimed = connection.execute(
                    """INSERT INTO trial_grant_emails (email_digest)
                       VALUES (%s)
                       ON CONFLICT (email_digest) DO NOTHING
                       RETURNING email_digest""",
                    (email_digest,),
                ).fetchone()
                if email_claimed is not None:
                    inserted = connection.execute(
                        """INSERT INTO credit_ledger (user_id, event_key, event_type, delta, bucket, meta)
                           VALUES (%s, %s, 'TRIAL_GRANT', %s, 'TRIAL', '{}'::jsonb)
                           ON CONFLICT (event_key) DO NOTHING
                           RETURNING id""",
                        (user.id, event_key, grant_amount),
                    ).fetchone()
                    if inserted is not None:
                        connection.execute(
                            "UPDATE users SET trial_credits = trial_credits + %s, updated_at = now() WHERE id = %s",
                            (grant_amount, user.id),
                        )

        updated = connection.execute(
            f"""UPDATE users
                SET email_verified_at = COALESCE(email_verified_at, now()),
                    updated_at = now()
                WHERE id = %s
                RETURNING {USER_SELECT_COLS}""",
            (user.id,),
        ).fetchone()
        connection.execute(
            "DELETE FROM auth_limits WHERE scope = %s AND subject_hash = %s",
            ("verify_email_actor", security.subject_digest(str(user.id))),
        )
    response.headers["Cache-Control"] = "no-store"
    return {"user": user_json(updated)}


def resend_verification_code(request: Request, response: Response, user: Principal) -> dict:
    settings = get_settings()
    source = security.client_ip(request)
    keys = [
        ("resend_verify_actor", security.subject_digest(str(user.id)), settings.auth_account_limit),
        ("resend_verify_source", security.subject_digest(source), settings.auth_source_limit),
    ]
    with database.connect() as connection:
        wait = security.enforce_fixed_window_rate(connection, keys, window_seconds=settings.auth_window_seconds)
        if wait > 0:
            raise RateLimitError("RATE_LIMITED", "Please try again later", retry_after=wait)
        user_row = connection.execute(
            f"SELECT {USER_SELECT_COLS} FROM users WHERE id = %s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if user_row is None:
            raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
        if user_row.get("email_verified_at") is not None:
            raise ConflictError("ALREADY_VERIFIED", "Email is already verified")
        code = _issue_verification_code(
            connection,
            user_id=user.id,
            email_normalized=user_row["email_normalized"],
            purpose=PURPOSE_REGISTER_VERIFY,
            enforce_cooldown=True,
        )
        if code is None:
            connection.commit()
            raise RateLimitError(
                "RATE_LIMITED",
                "Please wait before requesting another code",
                retry_after=CODE_COOLDOWN_SECONDS,
            )
    sent = _send_verification_email_safely(
        to_email=user_row["email_normalized"],
        code=code,
        purpose=PURPOSE_REGISTER_VERIFY,
        language=user_row["language_preference"],
    )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "verification_email_sent": sent}


def forgot_password(
    request: Request,
    response: Response,
    *,
    email: str,
    turnstile_token: str | None = None,
    background_tasks: BackgroundTasks | None = None,
) -> dict:
    security.check_origin(request)
    settings = get_settings()
    source = security.client_ip(request)
    turnstile_service.verify_turnstile(turnstile_token, remote_ip=None if source == "unknown" else source)
    keys = [
        ("forgot_account", security.subject_digest(email), settings.auth_account_limit),
        ("forgot_source", security.subject_digest(source), settings.auth_source_limit),
    ]
    code: str | None = None
    target_lang = "zh"
    with database.connect() as connection:
        wait = security.enforce_fixed_window_rate(connection, keys, window_seconds=settings.auth_window_seconds)
        if wait > 0:
            raise RateLimitError("RATE_LIMITED", "Please try again later", retry_after=wait)
        user_row = connection.execute(
            "SELECT id, email_normalized, language_preference, disabled_at FROM users WHERE email_normalized = %s FOR UPDATE",
            (email,),
        ).fetchone()
        if user_row is not None and user_row["disabled_at"] is None:
            target_lang = user_row["language_preference"]
            code = _issue_verification_code(
                connection,
                user_id=user_row["id"],
                email_normalized=user_row["email_normalized"],
                purpose=PURPOSE_PASSWORD_RESET,
                enforce_cooldown=True,
            )
    if code is not None:
        if background_tasks is not None:
            background_tasks.add_task(
                _send_verification_email_safely,
                to_email=email,
                code=code,
                purpose=PURPOSE_PASSWORD_RESET,
                language=target_lang,
            )
        else:
            _send_verification_email_safely(
                to_email=email,
                code=code,
                purpose=PURPOSE_PASSWORD_RESET,
                language=target_lang,
            )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


def reset_password(
    request: Request,
    response: Response,
    *,
    email: str,
    code: str,
    new_password: str,
) -> dict:
    security.check_origin(request)
    settings = get_settings()
    source = security.client_ip(request)
    email_digest = security.subject_digest(email)
    keys = [
        ("reset_account", email_digest, settings.auth_account_limit),
        ("reset_source", security.subject_digest(source), settings.auth_source_limit),
    ]
    with database.connect() as connection:
        # Lock login_account together with reset_* in sorted order to match login_user and avoid AB-BA deadlocks.
        security.acquire_limit_locks(connection, [*keys, ("login_account", email_digest, 0)])
        if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
            raise RateLimitError("RATE_LIMITED", "Please try again later")
        user_row = connection.execute(
            "SELECT id, email_normalized, disabled_at FROM users WHERE email_normalized = %s FOR UPDATE",
            (email,),
        ).fetchone()
        if user_row is None or user_row["disabled_at"] is not None:
            verify_verification_code_hash(code, _DUMMY_CODE_HASH)
            security.record_sliding_failure(connection, keys, block_seconds=settings.auth_block_seconds)
            connection.commit()
            raise AuthError("INVALID_CODE", "Verification code is invalid or expired", status=400)

        code_row = connection.execute(
            """SELECT id, code_hash, attempt_count, expires_at
               FROM email_verification_codes
               WHERE user_id = %s AND email_normalized = %s AND purpose = %s AND consumed_at IS NULL
               ORDER BY created_at DESC
               LIMIT 1
               FOR UPDATE""",
            (user_row["id"], user_row["email_normalized"], PURPOSE_PASSWORD_RESET),
        ).fetchone()
        try:
            _check_and_consume_code(
                connection,
                code_row,
                code,
                failure_limit_keys=keys,
                block_seconds=settings.auth_block_seconds,
            )
        except AuthError as exc:
            if exc.code == "CODE_LOCKED":
                raise AuthError("INVALID_CODE", "Verification code is invalid or expired", status=400) from None
            raise

        hashed = security.password_hash(new_password)
        connection.execute(
            "UPDATE users SET password_hash = %s, updated_at = now() WHERE id = %s",
            (hashed, user_row["id"]),
        )
        connection.execute(
            "UPDATE sessions SET revoked_at = now() WHERE user_id = %s AND revoked_at IS NULL",
            (user_row["id"],),
        )
        connection.execute(
            "DELETE FROM auth_limits WHERE scope IN ('login_account', 'reset_account') AND subject_hash = %s",
            (security.subject_digest(email),),
        )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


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
