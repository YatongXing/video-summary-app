"""Self-service account profile, credential, theme preference, and hard-deletion routes."""

from __future__ import annotations

import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
import psycopg
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app import auth, database, deletion_control, maintenance, object_store

router = APIRouter(prefix="/account")


def connect():
    return database.connect()


class UsernameUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(max_length=64)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        return auth.normalize_username(value)


class EmailUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return auth.normalize_email(value)


class PasswordUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class PreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme_preference: Literal["system", "light", "gray", "black"] | None = None
    language_preference: Literal["zh", "en"] | None = None

    @model_validator(mode="after")
    def require_at_least_one_preference(self):
        if self.theme_preference is None and self.language_preference is None:
            raise ValueError("At least one preference must be provided")
        return self


class AccountDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)


@router.patch("/username")
def update_username(
    data: UsernameUpdate,
    response: Response,
    user: auth.Principal = Depends(auth.mutation_user),
):
    maintenance.ensure_open()
    with connect() as connection:
        row = connection.execute(
            """UPDATE users
            SET username=%s, updated_at=now()
            WHERE id=%s AND disabled_at IS NULL
            RETURNING id, email_normalized, username, role, theme_preference, language_preference""",
            (data.username, user.id),
        ).fetchone()
        maintenance.ensure_open()
    if row is None:
        return JSONResponse({"detail": "Login required"}, status_code=401)
    response.headers["Cache-Control"] = "no-store"
    return {"user": auth.user_json(row)}


@router.patch("/email")
def update_email(
    data: EmailUpdate,
    request: Request,
    response: Response,
    user: auth.Principal = Depends(auth.mutation_user),
):
    maintenance.ensure_open()
    keys = auth.limit_keys(request, user.email)
    with connect() as connection:
        if not auth.prepare_limits(connection, keys):
            maintenance.ensure_open()
            return JSONResponse({"detail": "Please try again later"}, status_code=429)
        row = connection.execute(
            "SELECT * FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if row is None or not auth.verify_password(data.current_password, row["password_hash"]):
            auth.record_limit(connection, keys)
            maintenance.ensure_open()
            return JSONResponse({"detail": "Current password incorrect"}, status_code=401)
        connection.execute(
            "UPDATE auth_limits SET failure_count=0, blocked_until=NULL, window_started_at=now() "
            "WHERE scope=%s AND subject_hash=%s",
            ("login_account", auth.digest(row["email_normalized"])),
        )
        if data.email == row["email_normalized"]:
            maintenance.ensure_open()
            response.headers["Cache-Control"] = "no-store"
            return {"user": auth.user_json(row)}
        try:
            with connection.transaction():
                updated = connection.execute(
                    """UPDATE users
                    SET email_normalized=%s, updated_at=now()
                    WHERE id=%s AND disabled_at IS NULL
                    RETURNING id, email_normalized, username, role, theme_preference, language_preference""",
                    (data.email, user.id),
                ).fetchone()
        except psycopg.errors.UniqueViolation:
            maintenance.ensure_open()
            return JSONResponse({"detail": "Email already in use"}, status_code=409)
        connection.execute(
            "DELETE FROM auth_limits WHERE scope=%s AND subject_hash=%s",
            ("login_account", auth.digest(row["email_normalized"])),
        )
        maintenance.ensure_open()
    response.headers["Cache-Control"] = "no-store"
    return {"user": auth.user_json(updated)}


@router.patch("/password", status_code=204)
def update_password(
    data: PasswordUpdate,
    request: Request,
    response: Response,
    user: auth.Principal = Depends(auth.mutation_user),
):
    maintenance.ensure_open()
    keys = auth.limit_keys(request, user.email)
    with connect() as connection:
        if not auth.prepare_limits(connection, keys):
            maintenance.ensure_open()
            return JSONResponse({"detail": "Please try again later"}, status_code=429)
        row = connection.execute(
            "SELECT * FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if row is None or not auth.verify_password(data.current_password, row["password_hash"]):
            auth.record_limit(connection, keys)
            maintenance.ensure_open()
            return JSONResponse({"detail": "Current password incorrect"}, status_code=401)
        connection.execute(
            "UPDATE auth_limits SET failure_count=0, blocked_until=NULL, window_started_at=now() "
            "WHERE scope=%s AND subject_hash=%s",
            ("login_account", auth.digest(row["email_normalized"])),
        )
        hashed = auth.password_hash(data.new_password)
        connection.execute(
            "UPDATE users SET password_hash=%s, updated_at=now() WHERE id=%s",
            (hashed, user.id),
        )
        # Keep the current session active while revoking other device sessions.
        connection.execute(
            "UPDATE sessions SET revoked_at=now() WHERE user_id=%s AND id<>%s AND revoked_at IS NULL",
            (user.id, user.session_id),
        )
        maintenance.ensure_open()
    response.headers["Cache-Control"] = "no-store"


@router.patch("/preferences")
def update_preferences(
    data: PreferencesUpdate,
    response: Response,
    user: auth.Principal = Depends(auth.mutation_user),
):
    maintenance.ensure_open()
    with connect() as connection:
        row = connection.execute(
            """UPDATE users
            SET theme_preference=COALESCE(%s, theme_preference),
                language_preference=COALESCE(%s, language_preference),
                updated_at=now()
            WHERE id=%s AND disabled_at IS NULL
            RETURNING id, email_normalized, username, role, theme_preference, language_preference""",
            (data.theme_preference, data.language_preference, user.id),
        ).fetchone()
        maintenance.ensure_open()
    if row is None:
        return JSONResponse({"detail": "Login required"}, status_code=401)
    response.headers["Cache-Control"] = "no-store"
    return {"user": auth.user_json(row)}


@router.delete("", status_code=204)
def delete_account(
    data: AccountDeleteRequest,
    request: Request,
    response: Response,
    user: auth.Principal = Depends(auth.mutation_user),
):
    maintenance.ensure_open()
    keys = auth.limit_keys(request, user.email)
    with connect() as connection:
        if not auth.prepare_limits(connection, keys):
            maintenance.ensure_open()
            return JSONResponse({"detail": "Please try again later"}, status_code=429)
        row = connection.execute(
            "SELECT * FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if row is None or not auth.verify_password(data.current_password, row["password_hash"]):
            auth.record_limit(connection, keys)
            maintenance.ensure_open()
            return JSONResponse({"detail": "Current password incorrect"}, status_code=401)
        if row["role"] == "ADMIN":
            admins = connection.execute(
                "SELECT id FROM users WHERE role='ADMIN' AND disabled_at IS NULL FOR UPDATE"
            ).fetchall()
            if len(admins) <= 1:
                maintenance.ensure_open()
                return JSONResponse(
                    {"code": "LAST_ADMIN_PROTECTED", "detail": "Cannot delete the last administrator account"},
                    status_code=409,
                )
        task_rows = connection.execute(
            "SELECT id, status FROM tasks WHERE user_id=%s FOR UPDATE",
            (user.id,),
        ).fetchall()
        if any(task["status"] == "PROCESSING" for task in task_rows):
            maintenance.ensure_open()
            return JSONResponse(
                {
                    "code": "ACTIVE_TASKS_EXIST",
                    "detail": "Cancel or wait for processing tasks before deleting account",
                },
                status_code=409,
            )
        asset_rows = connection.execute(
            """SELECT storage_key FROM media_assets
            WHERE user_id=%s AND cleanup_state<>'DELETED'
            AND (storage_backend='S3' OR storage_backend LIKE 'S3:%%')""",
            (user.id,),
        ).fetchall()
        import_rows = connection.execute(
            """SELECT object_key FROM input_imports
            WHERE user_id=%s AND (storage_backend='S3' OR storage_backend LIKE 'S3:%%')""",
            (user.id,),
        ).fetchall()
        s3_keys = list(
            dict.fromkeys(
                [item["storage_key"] for item in asset_rows]
                + [item["object_key"] for item in import_rows]
            )
        )
        if s3_keys and (
            os.environ.get("S3_ENDPOINT_URL")
            or object_store.delete_original.__module__ != object_store.__name__
        ):
            try:
                for key in s3_keys:
                    object_store.delete_original(key)
            except Exception:
                maintenance.ensure_open()
                return JSONResponse(
                    {"code": "STORAGE_UNAVAILABLE", "detail": "Unable to delete stored media files"},
                    status_code=503,
                )

        journal_root = deletion_control._root()
        if journal_root is not None:
            for task in task_rows:
                try:
                    (journal_root / f"{UUID(str(task['id']))}.json").unlink(missing_ok=True)
                except OSError:
                    pass

        for stmt in (
            "DELETE FROM cleanup_alerts WHERE user_id=%s",
            "DELETE FROM cleanup_jobs WHERE user_id=%s",
            "DELETE FROM support_requests WHERE user_id=%s",
            "DELETE FROM evaluation_links WHERE user_id=%s",
            "DELETE FROM media_assets WHERE user_id=%s",
            "DELETE FROM task_consents WHERE user_id=%s",
            "DELETE FROM task_results WHERE user_id=%s",
            "DELETE FROM model_calls WHERE user_id=%s",
            "DELETE FROM quota_events WHERE user_id=%s",
            "DELETE FROM retry_events WHERE user_id=%s",
            "DELETE FROM schedule_events WHERE user_id=%s",
            "DELETE FROM task_attempts WHERE user_id=%s",
            "DELETE FROM tasks WHERE user_id=%s",
            "DELETE FROM input_imports WHERE user_id=%s",
            "DELETE FROM sessions WHERE user_id=%s",
        ):
            connection.execute(stmt, (user.id,))
        connection.execute(
            "UPDATE audit_events SET actor_user_id=NULL WHERE actor_user_id=%s AND target_user_id<>%s",
            (user.id, user.id),
        )
        connection.execute("DELETE FROM audit_events WHERE target_user_id=%s", (user.id,))
        connection.execute(
            "DELETE FROM auth_limits WHERE scope=%s AND subject_hash=%s",
            ("login_account", auth.digest(row["email_normalized"])),
        )
        connection.execute("DELETE FROM users WHERE id=%s", (user.id,))
        remaining_sessions = auth.load_valid_account_sessions(connection, auth.parse_account_tokens(request))
        maintenance.ensure_open()
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    auth.set_accounts_cookie(response, [token for token, _ in remaining_sessions])
    response.headers["Cache-Control"] = "no-store"
