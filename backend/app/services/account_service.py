"""Self-service account profile, credentials, preferences, and hard deletion service."""

from __future__ import annotations

from fastapi import Request, Response
import psycopg

from app.core import database, security, storage
from app.core.config import get_settings
from app.core.errors import AppError, AuthError, ConflictError, RateLimitError
from app.services import auth_service

ADMIN_MUTATION_LOCK_ID = 773509001


def _collect_user_storage_keys(connection, user_id) -> list[str]:
    assets = connection.execute(
        "SELECT storage_key FROM media_assets WHERE user_id=%s AND cleanup_state<>'DELETED'",
        (user_id,),
    ).fetchall()
    pending_intents = connection.execute(
        """SELECT storage_key FROM upload_intents
           WHERE user_id=%s
             AND (status='PENDING'
                  OR (status IN ('EXPIRED', 'ABORTED') AND object_deleted_at IS NULL))""",
        (user_id,),
    ).fetchall()
    return list(dict.fromkeys([item["storage_key"] for item in assets] + [item["storage_key"] for item in pending_intents]))


def _verify_current_password(connection, request: Request, user: auth_service.Principal, current_password: str) -> dict:
    settings = get_settings()
    keys = auth_service.limit_keys(request, user.email)
    if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
        raise RateLimitError("RATE_LIMITED", "Please try again later")
    row = connection.execute(
        "SELECT * FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE",
        (user.id,),
    ).fetchone()
    if row is None or not security.verify_password(current_password, row["password_hash"]):
        security.record_sliding_failure(connection, keys, block_seconds=settings.auth_block_seconds)
        connection.commit()
        raise AuthError("INVALID_PASSWORD", "Current password incorrect", status=401)
    connection.execute(
        "UPDATE auth_limits SET failure_count=0, blocked_until=NULL, window_started_at=now() "
        "WHERE scope=%s AND subject_hash=%s",
        ("login_account", security.subject_digest(row["email_normalized"])),
    )
    return row


def update_username(user: auth_service.Principal, username: str, response: Response) -> dict:
    with database.connect() as connection:
        row = connection.execute(
            f"""UPDATE users SET username=%s, updated_at=now()
                WHERE id=%s AND disabled_at IS NULL
                RETURNING {auth_service.USER_SELECT_COLS}""",
            (username, user.id),
        ).fetchone()
    if row is None:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
    response.headers["Cache-Control"] = "no-store"
    return {"user": auth_service.user_json(row)}


def update_email(user: auth_service.Principal, current_password: str, new_email: str, request: Request, response: Response) -> dict:
    settings = get_settings()
    rate_keys = [
        ("update_email_actor", security.subject_digest(str(user.id)), 5),
        ("update_email_target", security.subject_digest(new_email), 3),
    ]
    with database.connect() as connection:
        wait = security.enforce_fixed_window_rate(connection, rate_keys, window_seconds=settings.auth_window_seconds)
        if wait > 0:
            connection.commit()
            raise RateLimitError("RATE_LIMITED", "Please try again later", retry_after=wait)
        row = _verify_current_password(connection, request, user, current_password)
        if new_email == row["email_normalized"]:
            response.headers["Cache-Control"] = "no-store"
            return {"user": auth_service.user_json(row)}
        try:
            with connection.transaction():
                updated = connection.execute(
                    f"""UPDATE users SET email_normalized=%s, email_verified_at=NULL, updated_at=now()
                        WHERE id=%s AND disabled_at IS NULL
                        RETURNING {auth_service.USER_SELECT_COLS}""",
                    (new_email, user.id),
                ).fetchone()
                connection.execute(
                    "UPDATE email_verification_codes SET consumed_at=now() WHERE user_id=%s AND consumed_at IS NULL",
                    (user.id,),
                )
        except psycopg.errors.UniqueViolation:
            connection.commit()
            raise ConflictError("EMAIL_IN_USE", "Email already in use") from None
        connection.execute(
            "DELETE FROM auth_limits WHERE scope=%s AND subject_hash=%s",
            ("login_account", security.subject_digest(row["email_normalized"])),
        )
    sent = False
    if settings.email_verification_required:
        sent = auth_service.issue_and_send_register_verification(
            user_id=updated["id"],
            email=updated["email_normalized"],
            language=updated["language_preference"],
            enforce_cooldown=True,
        )
    response.headers["Cache-Control"] = "no-store"
    return {"user": auth_service.user_json(updated), "verification_email_sent": sent}


def update_password(user: auth_service.Principal, current_password: str, new_password: str, request: Request, response: Response) -> None:
    with database.connect() as connection:
        _verify_current_password(connection, request, user, current_password)
        hashed = security.password_hash(new_password)
        connection.execute("UPDATE users SET password_hash=%s, updated_at=now() WHERE id=%s", (hashed, user.id))
        connection.execute(
            "UPDATE sessions SET revoked_at=now() WHERE user_id=%s AND id<>%s AND revoked_at IS NULL",
            (user.id, user.session_id),
        )
    response.headers["Cache-Control"] = "no-store"


def update_preferences(
    user: auth_service.Principal,
    *,
    theme_preference: str | None,
    language_preference: str | None,
    response: Response,
) -> dict:
    with database.connect() as connection:
        row = connection.execute(
            f"""UPDATE users
                SET theme_preference = COALESCE(%s, theme_preference),
                    language_preference = COALESCE(%s, language_preference),
                    updated_at = now()
                WHERE id=%s AND disabled_at IS NULL
                RETURNING {auth_service.USER_SELECT_COLS}""",
            (theme_preference, language_preference, user.id),
        ).fetchone()
    if row is None:
        raise AuthError("LOGIN_REQUIRED", "Login required", status=401)
    response.headers["Cache-Control"] = "no-store"
    return {"user": auth_service.user_json(row)}


def delete_account(user: auth_service.Principal, current_password: str, request: Request, response: Response) -> None:
    # Phase 1 (short tx): verify password, guards, and collect S3 object keys without holding locks across HTTP.
    with database.connect() as connection:
        if user.role == "ADMIN":
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (ADMIN_MUTATION_LOCK_ID,))
        row = _verify_current_password(connection, request, user, current_password)
        saved_pw_hash = row["password_hash"]
        saved_email = row["email_normalized"]
        if row["role"] == "ADMIN":
            admins = connection.execute(
                "SELECT id FROM users WHERE role='ADMIN' AND disabled_at IS NULL ORDER BY id FOR UPDATE"
            ).fetchall()
            if len(admins) <= 1:
                raise ConflictError("LAST_ADMIN_PROTECTED", "Cannot delete the last administrator account")
        active = connection.execute(
            "SELECT 1 FROM tasks WHERE user_id=%s AND status IN ('QUEUED', 'PROCESSING') LIMIT 1",
            (user.id,),
        ).fetchone()
        if active:
            raise ConflictError("ACTIVE_TASKS_EXIST", "Cancel or wait for queued or processing tasks before deleting account")
        keys = _collect_user_storage_keys(connection, user.id)

    # Phase 2 (no DB connection/locks held): delete S3 objects.
    if keys and get_settings().s3_bucket:
        for key in keys:
            if not storage.delete_object(key):
                raise AppError("STORAGE_UNAVAILABLE", "Unable to delete stored media files", status=503)

    # Phase 3 (short tx): re-verify guards and delete user row.
    with database.connect() as connection:
        if user.role == "ADMIN":
            connection.execute("SELECT pg_advisory_xact_lock(%s)", (ADMIN_MUTATION_LOCK_ID,))
        reloaded = connection.execute(
            "SELECT id, role, password_hash FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if reloaded is None or reloaded["password_hash"] != saved_pw_hash:
            raise AuthError("INVALID_PASSWORD", "Current password incorrect", status=401)
        if reloaded["role"] == "ADMIN":
            admins = connection.execute(
                "SELECT id FROM users WHERE role='ADMIN' AND disabled_at IS NULL ORDER BY id FOR UPDATE"
            ).fetchall()
            if len(admins) <= 1:
                raise ConflictError("LAST_ADMIN_PROTECTED", "Cannot delete the last administrator account")
        active = connection.execute(
            "SELECT 1 FROM tasks WHERE user_id=%s AND status IN ('QUEUED', 'PROCESSING') LIMIT 1",
            (user.id,),
        ).fetchone()
        if active:
            raise ConflictError("ACTIVE_TASKS_EXIST", "Cancel or wait for queued or processing tasks before deleting account")
        current_keys = _collect_user_storage_keys(connection, user.id)
        if set(current_keys) - set(keys):
            raise ConflictError("CONCURRENT_UPLOAD_IN_PROGRESS", "检测到新的上传任务，请稍后重试注销。")
        connection.execute(
            "DELETE FROM auth_limits WHERE scope=%s AND subject_hash=%s",
            ("login_account", security.subject_digest(saved_email)),
        )
        # Foreign keys cascade to sessions, tasks, attempts, results, media_assets, model_calls, events.
        connection.execute("DELETE FROM users WHERE id=%s", (user.id,))
    response.delete_cookie(auth_service.COOKIE_NAME, path="/")
    response.headers["Cache-Control"] = "no-store"
