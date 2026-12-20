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


def request_delete(task_id: UUID, user_id: UUID, *, reason: str = "USER_DELETE") -> dict:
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
            connection.execute(
                """UPDATE tasks
                   SET deletion_requested_at=%s,
                       status=CASE WHEN status IN ('QUEUED', 'PROCESSING') THEN 'CANCELLED' ELSE status END,
                       finished_at=CASE WHEN status IN ('QUEUED', 'PROCESSING') THEN %s ELSE finished_at END,
                       lease_generation=lease_generation+1,
                       lease_owner=NULL,
                       lease_expires_at=NULL,
                       next_retry_at=NULL,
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
            connection.execute("DELETE FROM audit_events WHERE task_id=%s AND retention_class='TASK_30D'", (task_id,))
            task_service.record_audit(
                connection,
                task,
                reason,
                "REQUESTED",
                now,
                event_type="TASK_DELETION",
                retention_class="DELETION_90D",
                actor_id=user_id if reason == "USER_DELETE" else None,
            )
        return {"task_id": str(task_id), "status": "DELETING"}


def run_cleanup_pass() -> int:
    """Expire old tasks, remove S3 assets for deleted tasks, and prune aged audit records."""
    settings = get_settings()
    now = quota_service.utcnow()
    cleaned_objects = 0

    # 1. Mark tasks past retention window for deletion.
    retention_cutoff = now - timedelta(days=settings.task_retention_days)
    with database.connect(bounded=True) as connection:
        expired = connection.execute(
            "SELECT id, user_id FROM tasks WHERE created_at <= %s AND deletion_requested_at IS NULL LIMIT 100",
            (retention_cutoff,),
        ).fetchall()
    for row in expired:
        try:
            request_delete(row["id"], row["user_id"], reason="RETENTION_EXPIRED")
        except Exception as exc:
            logger.warning("Failed to expire task %s: %s", row["id"], type(exc).__name__)

    # 2. Delete S3 objects belonging to deletion-requested tasks.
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

    # 3. Mark tasks fully deleted once all registered media assets are deleted.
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
        # 4. Prune old deleted tasks and expired audit logs.
        audit_cutoff = now - timedelta(days=settings.audit_deletion_retention_days)
        connection.execute(
            "DELETE FROM audit_events WHERE retention_class='DELETION_90D' AND created_at <= %s",
            (audit_cutoff,),
        )
        connection.execute(
            "DELETE FROM audit_events WHERE retention_class='TASK_30D' AND created_at <= %s",
            (retention_cutoff,),
        )
        connection.execute(
            "DELETE FROM tasks WHERE deleted_at IS NOT NULL AND deleted_at <= %s",
            (audit_cutoff,),
        )
    return cleaned_objects
