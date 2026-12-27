"""Pure PostgreSQL + S3 task deletion and retention cleanup service."""

from __future__ import annotations

from datetime import timedelta
import logging
from pathlib import Path
import shutil
import threading
import time
from uuid import UUID

from app.core import database, storage
from app.core.config import get_settings
from app.core.errors import NotFoundError
from app.services import quota_service, task_service

logger = logging.getLogger(__name__)
_TEMP_WORK_PREFIXES = ("upload-", "task-", "complete-")
_INTENT_BACKOFF_MAX_ENTRIES = 1000
_intent_backoff_lock = threading.Lock()
_intent_retry_after: dict[UUID, tuple[float, int]] = {}
_pending_delete_retry_after: dict[str, tuple[float, int]] = {}


def reset_intent_backoff() -> None:
    with _intent_backoff_lock:
        _intent_retry_after.clear()
        _pending_delete_retry_after.clear()


def _backed_off_intent_ids(now_mono: float) -> list[UUID]:
    with _intent_backoff_lock:
        expired = [iid for iid, (until, _fails) in _intent_retry_after.items() if until <= now_mono]
        for iid in expired:
            _intent_retry_after.pop(iid, None)
        return list(_intent_retry_after.keys())


def _record_intent_delete_failure(intent_id: UUID, now_mono: float) -> None:
    with _intent_backoff_lock:
        if len(_intent_retry_after) >= _INTENT_BACKOFF_MAX_ENTRIES and intent_id not in _intent_retry_after:
            oldest_key = min(_intent_retry_after, key=lambda k: _intent_retry_after[k][0])
            _intent_retry_after.pop(oldest_key, None)
        prev_fails = _intent_retry_after.get(intent_id, (0.0, 0))[1]
        fails = prev_fails + 1
        delay = min(300.0, 30.0 * (2 ** (fails - 1)))
        _intent_retry_after[intent_id] = (now_mono + delay, fails)


def _backed_off_pending_delete_keys(now_mono: float) -> list[str]:
    with _intent_backoff_lock:
        expired = [k for k, (until, _fails) in _pending_delete_retry_after.items() if until <= now_mono]
        for k in expired:
            _pending_delete_retry_after.pop(k, None)
        return list(_pending_delete_retry_after.keys())


def _record_pending_delete_failure(storage_key: str, now_mono: float) -> None:
    with _intent_backoff_lock:
        if len(_pending_delete_retry_after) >= _INTENT_BACKOFF_MAX_ENTRIES and storage_key not in _pending_delete_retry_after:
            oldest_key = min(_pending_delete_retry_after, key=lambda k: _pending_delete_retry_after[k][0])
            _pending_delete_retry_after.pop(oldest_key, None)
        prev_fails = _pending_delete_retry_after.get(storage_key, (0.0, 0))[1]
        fails = prev_fails + 1
        delay = min(300.0, 30.0 * (2 ** (fails - 1)))
        _pending_delete_retry_after[storage_key] = (now_mono + delay, fails)


def _clear_pending_delete_failure(storage_key: str) -> None:
    with _intent_backoff_lock:
        _pending_delete_retry_after.pop(storage_key, None)


def _clear_intent_delete_failure(intent_id: UUID) -> None:
    with _intent_backoff_lock:
        _intent_retry_after.pop(intent_id, None)


def cleanup_stale_work_dirs(work_dir: Path, *, max_age_seconds: int = 3600) -> int:
    """Remove orphaned upload-*/task-*/complete-* temp directories strictly inside work_dir."""
    root = work_dir.resolve()
    if not root.is_dir():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for child in root.iterdir():
        if child.is_symlink() or not child.is_dir():
            continue
        if not child.name.startswith(_TEMP_WORK_PREFIXES):
            continue
        try:
            if child.resolve().parent != root:
                continue
            if child.stat().st_mtime > cutoff:
                continue
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
        except OSError:
            continue
    return removed


def request_delete(task_id: UUID, user_id: UUID) -> dict:
    """Soft-delete task immediately and purge private bodies; physical S3 objects cleaned asynchronously."""
    with database.connect(bounded=True) as connection:
        task_service.lock_user(connection, user_id)
        task = connection.execute(
            "SELECT * FROM tasks WHERE id=%s AND user_id=%s FOR UPDATE",
            (task_id, user_id),
        ).fetchone()
        if task is None:
            raise NotFoundError("TASK_NOT_FOUND", "任务不存在。")
        now = quota_service.utcnow()
        if task["deletion_requested_at"] is None:
            if task["status"] in ("QUEUED", "PROCESSING"):
                quota_service.refund_task_credits(connection, task, reason="TASK_DELETED")
            connection.execute(
                """UPDATE tasks
                   SET deletion_requested_at=%s,
                       status=CASE WHEN status IN ('QUEUED', 'PROCESSING') THEN 'CANCELLED' ELSE status END,
                       finished_at=CASE WHEN status IN ('QUEUED', 'PROCESSING') THEN %s ELSE finished_at END,
                       lease_generation=lease_generation+1,
                       lease_owner=NULL,
                       lease_expires_at=NULL,
                       cooldown_until=NULL,
                       display_filename=NULL,
                       source_url=NULL,
                       source_meta=NULL,
                       transcript=NULL,
                       subtitles=NULL,
                       visual_facts_cache=NULL,
                       extra_prompt=''
                   WHERE id=%s""",
                (now, now, task_id),
            )
            connection.execute(
                """UPDATE task_attempts
                   SET status='CANCELLED', finished_at=%s, failure_category='USER_CANCELLED', failure_code='TASK_DELETED'
                   WHERE task_id=%s AND status='PROCESSING'""",
                (now, task_id),
            )
            connection.execute("DELETE FROM task_results WHERE task_id=%s", (task_id,))
            connection.execute("DELETE FROM model_calls WHERE task_id=%s", (task_id,))
        return {"task_id": str(task_id), "status": "DELETING"}


def run_cleanup_pass() -> int:
    """Expire old tasks, clean expired upload intents, enforce media retention, and remove deleted assets."""
    settings = get_settings()
    now = quota_service.utcnow()
    cleaned_objects = 0

    # 0. Drain pending_object_deletes outbox from account deletions
    now_mono = time.monotonic()
    skipped_keys = _backed_off_pending_delete_keys(now_mono)
    with database.connect(bounded=True) as connection:
        if skipped_keys:
            outbox_rows = connection.execute(
                """SELECT storage_key FROM pending_object_deletes
                   WHERE NOT (storage_key = ANY(%s::text[]))
                   ORDER BY created_at ASC
                   LIMIT 50""",
                (skipped_keys,),
            ).fetchall()
        else:
            outbox_rows = connection.execute(
                """SELECT storage_key FROM pending_object_deletes
                   ORDER BY created_at ASC
                   LIMIT 50"""
            ).fetchall()
    for outbox_row in outbox_rows:
        skey = outbox_row["storage_key"]
        if storage.delete_object(skey):
            with database.connect(bounded=True) as connection:
                connection.execute("DELETE FROM pending_object_deletes WHERE storage_key=%s", (skey,))
            _clear_pending_delete_failure(skey)
            cleaned_objects += 1
        else:
            _record_pending_delete_failure(skey, time.monotonic())

    # 1. Clean expired PENDING and un-deleted EXPIRED/ABORTED upload_intents (crash-window safe, backoff failing IDs)
    now_mono = time.monotonic()
    skipped_ids = _backed_off_intent_ids(now_mono)
    with database.connect(bounded=True) as connection:
        if skipped_ids:
            expired_intents = connection.execute(
                """SELECT id, status, storage_key
                   FROM upload_intents
                   WHERE ((status = 'PENDING' AND expires_at < %s)
                          OR (status IN ('EXPIRED', 'ABORTED') AND object_deleted_at IS NULL))
                     AND NOT (id = ANY(%s::uuid[]))
                   ORDER BY expires_at ASC
                   LIMIT 50""",
                (now, skipped_ids),
            ).fetchall()
        else:
            expired_intents = connection.execute(
                """SELECT id, status, storage_key
                   FROM upload_intents
                   WHERE (status = 'PENDING' AND expires_at < %s)
                      OR (status IN ('EXPIRED', 'ABORTED') AND object_deleted_at IS NULL)
                   ORDER BY expires_at ASC
                   LIMIT 50""",
                (now,),
            ).fetchall()
    for intent in expired_intents:
        iid = intent["id"]
        delete_key: str | None = None
        if intent["status"] == "PENDING":
            with database.connect(bounded=True) as connection:
                claimed = connection.execute(
                    """UPDATE upload_intents
                       SET status = 'EXPIRED'
                       WHERE id = %s AND status = 'PENDING' AND expires_at < %s
                       RETURNING storage_key""",
                    (iid, now),
                ).fetchone()
            if claimed is None:
                continue
            delete_key = claimed["storage_key"]
        else:
            delete_key = intent["storage_key"]
        ok = storage.delete_object(delete_key)
        if ok:
            with database.connect(bounded=True) as connection:
                connection.execute(
                    "UPDATE upload_intents SET object_deleted_at = now() WHERE id = %s AND object_deleted_at IS NULL",
                    (iid,),
                )
            _clear_intent_delete_failure(iid)
            cleaned_objects += 1
        else:
            _record_intent_delete_failure(iid, time.monotonic())
            logger.warning("Failed to delete upload intent %s object; backed off for retry", iid)

    # 2. Enforce media retention hours on terminal tasks (preserve task_results; lock users -> tasks -> media_assets)
    media_cutoff = now - timedelta(hours=settings.media_retention_hours)
    with database.connect(bounded=True) as connection:
        stale_media = connection.execute(
            """SELECT a.id, a.task_id, a.user_id, a.storage_key
               FROM media_assets a
               JOIN tasks t ON t.id = a.task_id
               WHERE a.cleanup_state IN ('REGISTERED', 'FAILED')
                 AND t.deletion_requested_at IS NULL
                 AND t.status IN ('SUCCEEDED', 'FAILED', 'CANCELLED')
                 AND COALESCE(t.finished_at, t.created_at) <= %s
               ORDER BY (a.cleanup_state = 'FAILED') ASC, COALESCE(t.finished_at, t.created_at) ASC, a.id ASC
               LIMIT 50""",
            (media_cutoff,),
        ).fetchall()
    for asset in stale_media:
        delete_key: str | None = None
        with database.connect(bounded=True) as connection:
            connection.execute("SELECT id FROM users WHERE id = %s FOR UPDATE", (asset["user_id"],)).fetchone()
            locked_task = connection.execute(
                """SELECT id, status, deletion_requested_at, finished_at, created_at
                   FROM tasks
                   WHERE id = %s AND user_id = %s
                   FOR UPDATE""",
                (asset["task_id"], asset["user_id"]),
            ).fetchone()
            if (
                locked_task is None
                or locked_task["deletion_requested_at"] is not None
                or locked_task["status"] not in ("SUCCEEDED", "FAILED", "CANCELLED")
                or (locked_task["finished_at"] or locked_task["created_at"]) > media_cutoff
            ):
                continue
            locked_asset = connection.execute(
                """SELECT id, storage_key, cleanup_state
                   FROM media_assets
                   WHERE id = %s AND cleanup_state IN ('REGISTERED', 'FAILED')
                   FOR UPDATE""",
                (asset["id"],),
            ).fetchone()
            if locked_asset is None:
                continue
            # Flip to FAILED before calling S3 delete so concurrent request_retry sees MEDIA_EXPIRED immediately.
            connection.execute(
                "UPDATE media_assets SET cleanup_state = 'FAILED' WHERE id = %s",
                (locked_asset["id"],),
            )
            delete_key = locked_asset["storage_key"]
        if delete_key is None:
            continue
        ok = storage.delete_object(delete_key)
        if ok:
            with database.connect(bounded=True) as connection:
                connection.execute(
                    "UPDATE media_assets SET cleanup_state='DELETED', deleted_at=%s WHERE id=%s",
                    (quota_service.utcnow(), asset["id"]),
                )
            cleaned_objects += 1

    retention_cutoff = now - timedelta(days=settings.task_retention_days)
    with database.connect(bounded=True) as connection:
        expired = connection.execute(
            "SELECT id, user_id FROM tasks WHERE created_at <= %s AND deletion_requested_at IS NULL LIMIT 100",
            (retention_cutoff,),
        ).fetchall()
    for row in expired:
        try:
            request_delete(row["id"], row["user_id"])
        except Exception as exc:
            logger.warning("Failed to expire task %s: %s", row["id"], type(exc).__name__)

    with database.connect(bounded=True) as connection:
        assets = connection.execute(
            """SELECT a.id, a.task_id, a.storage_key
               FROM media_assets a
               JOIN tasks t ON t.id = a.task_id
               WHERE t.deletion_requested_at IS NOT NULL
                 AND a.cleanup_state <> 'DELETED'
               ORDER BY (a.cleanup_state = 'FAILED') ASC, a.created_at ASC, a.id ASC
               LIMIT 50"""
        ).fetchall()
    for asset in assets:
        ok = storage.delete_object(asset["storage_key"])
        with database.connect(bounded=True) as connection:
            if ok:
                connection.execute(
                    "UPDATE media_assets SET cleanup_state='DELETED', deleted_at=%s WHERE id=%s",
                    (quota_service.utcnow(), asset["id"]),
                )
                cleaned_objects += 1
            else:
                connection.execute(
                    "UPDATE media_assets SET cleanup_state='FAILED' WHERE id=%s",
                    (asset["id"],),
                )

    with database.connect(bounded=True) as connection:
        connection.execute(
            """UPDATE tasks t
               SET deleted_at = %s
               WHERE t.deletion_requested_at IS NOT NULL
                 AND t.deleted_at IS NULL
                 AND NOT EXISTS (
                     SELECT 1 FROM media_assets a
                     WHERE a.task_id = t.id AND a.cleanup_state <> 'DELETED'
                 )""",
            (now,),
        )
        connection.execute(
            "DELETE FROM tasks WHERE deleted_at IS NOT NULL AND deleted_at <= %s",
            (retention_cutoff,),
        )
        # 5. Batched TTL cleanup for ephemeral auth and upload tables
        ttl_7d = now - timedelta(days=7)
        ttl_1d = now - timedelta(days=1)
        connection.execute(
            """DELETE FROM email_verification_codes
               WHERE id IN (
                   SELECT id FROM email_verification_codes
                   WHERE COALESCE(consumed_at, expires_at) <= %s
                   LIMIT 500
               )""",
            (ttl_7d,),
        )
        connection.execute(
            """DELETE FROM sessions
               WHERE id IN (
                   SELECT id FROM sessions
                   WHERE (revoked_at IS NOT NULL AND revoked_at <= %s) OR expires_at <= %s
                   LIMIT 500
               )""",
            (ttl_7d, ttl_7d),
        )
        connection.execute(
            """DELETE FROM auth_limits
               WHERE (scope, subject_hash) IN (
                   SELECT scope, subject_hash FROM auth_limits
                   WHERE (blocked_until IS NULL OR blocked_until <= %s) AND window_started_at <= %s
                   LIMIT 500
                   FOR UPDATE SKIP LOCKED
               )""",
            (now, ttl_1d),
        )
        connection.execute(
            """DELETE FROM upload_intents
               WHERE id IN (
                   SELECT id FROM upload_intents
                   WHERE (status = 'COMPLETED'
                          OR (status IN ('EXPIRED', 'ABORTED') AND object_deleted_at IS NOT NULL))
                     AND created_at <= %s
                   LIMIT 500
               )""",
            (ttl_7d,),
        )
    return cleaned_objects
