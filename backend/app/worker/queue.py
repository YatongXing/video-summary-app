"""Pure PostgreSQL queue with SKIP LOCKED claiming, lease fencing, and stage updates."""

from __future__ import annotations

from datetime import timedelta

from app.core import database
from app.core.config import get_settings
from app.services import quota_service, task_service

QUEUE_LOCK_ID = 773506001


def _validate_worker_id(worker_id: str) -> None:
    if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 128:
        raise ValueError("Invalid worker identifier")


def recover_expired_leases() -> list[str]:
    """Fail expired PROCESSING tasks (refunding refundable credit) so they can be retried."""
    with database.connect(bounded=True) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (QUEUE_LOCK_ID,))
        now = quota_service.utcnow()
        rows = connection.execute(
            """SELECT id, user_id FROM tasks
               WHERE status='PROCESSING' AND (lease_expires_at IS NULL OR lease_expires_at <= %s)
               ORDER BY user_id, id""",
            (now,),
        ).fetchall()
        recovered: list[str] = []
        for row in rows:
            user = task_service.lock_user(connection, row["user_id"])
            task = connection.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (row["id"],)).fetchone()
            if task["status"] != "PROCESSING" or (task["lease_expires_at"] and task["lease_expires_at"] > now):
                continue
            if task["deletion_requested_at"] is not None or task["deleted_at"] is not None:
                connection.execute(
                    """UPDATE tasks SET status='CANCELLED', failure_category='USER_CANCELLED',
                           failure_code='DELETION_REQUESTED', finished_at=%s,
                           lease_owner=NULL, lease_expires_at=NULL
                       WHERE id=%s""",
                    (now, task["id"]),
                )
                connection.execute(
                    """UPDATE task_attempts SET status='CANCELLED', failure_category='USER_CANCELLED',
                           failure_code='DELETION_REQUESTED', finished_at=%s
                       WHERE task_id=%s AND status='PROCESSING'""",
                    (now, task["id"]),
                )
                task_service.record_audit(connection, task, "DELETION_REQUESTED", "CANCELLED", now)
            else:
                task_service.finish_locked_attempt(connection, user, task, now, "INTERNAL", "WORKER_LOST")
            connection.execute("UPDATE tasks SET lease_generation=lease_generation+1 WHERE id=%s", (task["id"],))
            recovered.append(str(task["id"]))
        return recovered


def _block_reason(connection, user: dict, task: dict, now) -> str | None:
    if user["disabled_at"] is not None:
        return "ACCOUNT_DISABLED"
    if task["cooldown_until"] and task["cooldown_until"] > now:
        return "COOLDOWN"
    if task["next_retry_at"] and task["next_retry_at"] > now:
        return "RETRY_WAIT"
    quota_service.recover_credits(connection, user, now)
    spent = connection.execute(
        "SELECT id FROM quota_events WHERE task_id=%s AND event_type='SPEND'",
        (task["id"],),
    ).fetchone()
    if user["role"] != "ADMIN" and not spent and user["credits_available"] <= 0:
        return "NO_CREDITS"
    return None


def claim_next(worker_id: str) -> dict | None:
    """Atomically claim the next eligible QUEUED task using SKIP LOCKED."""
    _validate_worker_id(worker_id)
    settings = get_settings()
    with database.connect(bounded=True) as connection:
        now = quota_service.utcnow()
        active_count = connection.execute(
            "SELECT count(*) AS n FROM tasks WHERE status='PROCESSING'"
        ).fetchone()["n"]
        if active_count >= settings.queue_global_concurrency:
            return None

        candidates = connection.execute(
            """SELECT id, user_id FROM tasks
               WHERE status='QUEUED'
                 AND deletion_requested_at IS NULL
                 AND deleted_at IS NULL
                 AND (cooldown_until IS NULL OR cooldown_until <= %s)
                 AND (next_retry_at IS NULL OR next_retry_at <= %s)
               ORDER BY submitted_at ASC, id ASC
               LIMIT 25
               FOR UPDATE SKIP LOCKED""",
            (now, now),
        ).fetchall()

        blocked_users: set = set()
        for row in candidates:
            user_id = row["user_id"]
            if user_id in blocked_users:
                continue
            user = task_service.lock_user(connection, user_id)
            task = connection.execute("SELECT * FROM tasks WHERE id=%s FOR UPDATE", (row["id"],)).fetchone()
            if task["status"] != "QUEUED" or task["deletion_requested_at"] is not None or task["deleted_at"] is not None:
                continue
            reason = _block_reason(connection, user, task, now)
            if reason is not None:
                blocked_users.add(user_id)
                continue
            if user["role"] == "USER":
                has_active = connection.execute(
                    "SELECT 1 FROM tasks WHERE user_id=%s AND status='PROCESSING' LIMIT 1",
                    (user_id,),
                ).fetchone()
                if has_active:
                    blocked_users.add(user_id)
                    continue
            if not quota_service.spend_credit_if_needed(connection, user, task["id"], now):
                blocked_users.add(user_id)
                continue

            # Re-check global concurrency inside lock.
            if connection.execute("SELECT count(*) AS n FROM tasks WHERE status='PROCESSING'").fetchone()["n"] >= settings.queue_global_concurrency:
                return None

            generation = task["lease_generation"] + 1
            attempt_number = connection.execute(
                "SELECT count(*) AS n FROM task_attempts WHERE task_id=%s",
                (task["id"],),
            ).fetchone()["n"]
            connection.execute(
                """INSERT INTO task_attempts (task_id, user_id, attempt_number, lease_generation, status, started_at)
                   VALUES (%s, %s, %s, %s, 'PROCESSING', %s)""",
                (task["id"], user_id, attempt_number, generation, now),
            )
            connection.execute(
                """UPDATE tasks
                   SET status='PROCESSING', stage='PREPARING', lease_generation=%s, lease_owner=%s,
                       started_at=%s, finished_at=NULL, lease_expires_at=%s, last_heartbeat_at=%s
                   WHERE id=%s""",
                (generation, worker_id, now, now + timedelta(seconds=settings.worker_lease_seconds), now, task["id"]),
            )
            task_service.record_audit(connection, task, "START", "PROCESSING", now)
            fresh = task_service.lock_task(connection, task["id"], user_id)
            serialized = task_service.serialize_task(connection, fresh, user, now)
            serialized["user_id"] = str(user_id)
            return serialized
        return None


def heartbeat(task_id, generation: int, worker_id: str) -> bool:
    _validate_worker_id(worker_id)
    settings = get_settings()
    with database.connect(bounded=True) as connection:
        try:
            user, task = task_service.lock_user_and_task(connection, task_id)
            now = quota_service.utcnow()
            task_service.assert_lease_fence(task, user, generation, worker_id, now)
        except Exception:
            return False
        connection.execute(
            "UPDATE tasks SET lease_expires_at=%s, last_heartbeat_at=%s WHERE id=%s",
            (now + timedelta(seconds=settings.worker_lease_seconds), now, task_id),
        )
        return True


def fenced_write(task_id, generation: int, worker_id: str, callback):
    _validate_worker_id(worker_id)
    with database.connect(bounded=True) as connection:
        user, task = task_service.lock_user_and_task(connection, task_id)
        now = quota_service.utcnow()
        task_service.assert_lease_fence(task, user, generation, worker_id, now)
        result = callback(connection, task)
        task_service.assert_lease_fence(task, user, generation, worker_id, quota_service.utcnow())
        return result


def update_stage(task_id, generation: int, worker_id: str, stage: str) -> None:
    try:
        fenced_write(
            task_id,
            generation,
            worker_id,
            lambda conn, _t: conn.execute("UPDATE tasks SET stage=%s WHERE id=%s", (stage, task_id)),
        )
    except Exception:
        pass
