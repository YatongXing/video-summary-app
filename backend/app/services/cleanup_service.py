"""Pure PostgreSQL + S3 task deletion and retention cleanup service."""

from __future__ import annotations

from datetime import timedelta
import logging
from uuid import UUID

from app.core import database, storage
from app.core.config import get_settings
from app.core.errors import NotFoundError
from app.services import quota_service, task_service

logger = logging.getLogger(__name__)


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

    # 1. Clean expired PENDING upload intents (claim status='EXPIRED' before deleting S3 object)
    with database.connect(bounded=True) as connection:
        expired_intents = connection.execute(
            """SELECT id
               FROM upload_intents
               WHERE status = 'PENDING' AND expires_at < %s
               LIMIT 50""",
            (now,),
        ).fetchall()
    for intent in expired_intents:
        with database.connect(bounded=True) as connection:
            claimed = connection.execute(
                """UPDATE upload_intents
                   SET status = 'EXPIRED'
                   WHERE id = %s AND status = 'PENDING' AND expires_at < %s
                   RETURNING storage_key""",
                (intent["id"], now),
            ).fetchone()
        if claimed is None:
            continue
        ok = storage.delete_object(claimed["storage_key"])
        if ok:
            cleaned_objects += 1
        else:
            logger.warning("Failed to delete expired upload intent %s object; reverting for retry", intent["id"])
            with database.connect(bounded=True) as connection:
                connection.execute(
                    "UPDATE upload_intents SET status = 'PENDING' WHERE id = %s AND status = 'EXPIRED'",
                    (intent["id"],),
                )

    # 2. Enforce media retention hours on terminal tasks (preserve task_results; retry FAILED cleanups)
    media_cutoff = now - timedelta(hours=settings.media_retention_hours)
    with database.connect(bounded=True) as connection:
        stale_media = connection.execute(
            """SELECT a.id, a.task_id, a.storage_key
               FROM media_assets a
               JOIN tasks t ON t.id = a.task_id
               WHERE a.cleanup_state IN ('REGISTERED', 'FAILED')
                 AND t.deletion_requested_at IS NULL
                 AND t.status IN ('SUCCEEDED', 'FAILED', 'CANCELLED')
                 AND COALESCE(t.finished_at, t.created_at) <= %s
               LIMIT 50""",
            (media_cutoff,),
        ).fetchall()
    for asset in stale_media:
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
    return cleaned_objects
