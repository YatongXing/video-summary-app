"""Task lifecycle service: metadata, listing, cancellation, retry, and admin queries."""

from __future__ import annotations

from datetime import timedelta
import math
import re
from uuid import UUID

from app.core import database, security
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, RateLimitError
from app.services import model_provider_service, quota_service

REFUNDABLE = frozenset({"INTERNAL", "EXTERNAL_TIMEOUT", "EXTERNAL_RATE_LIMIT", "EXTERNAL_UNAVAILABLE", "UNKNOWN"})
CATEGORIES = REFUNDABLE | {"USER_INPUT", "USER_CANCELLED"}


def lock_user(connection, user_id) -> dict:
    row = connection.execute("SELECT * FROM users WHERE id=%s FOR NO KEY UPDATE", (user_id,)).fetchone()
    if row is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")
    return row


def lock_task(connection, task_id, user_id) -> dict:
    row = connection.execute(
        "SELECT * FROM tasks WHERE id=%s AND user_id=%s FOR UPDATE",
        (task_id, user_id),
    ).fetchone()
    if row is None or row["deletion_requested_at"] is not None or row["deleted_at"] is not None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在。")
    return row


def lock_user_and_task(connection, task_id, user_id=None) -> tuple[dict, dict]:
    if user_id is None:
        found = connection.execute("SELECT user_id FROM tasks WHERE id=%s", (task_id,)).fetchone()
        if found is None:
            raise NotFoundError("TASK_NOT_FOUND", "任务不存在。")
        user_id = found["user_id"]
    return lock_user(connection, user_id), lock_task(connection, task_id, user_id)


def assert_lease_fence(task: dict, user: dict, generation: int, worker_id: str | None, now) -> None:
    if (
        task["status"] != "PROCESSING"
        or task["lease_generation"] != generation
        or (worker_id is not None and task["lease_owner"] != worker_id)
        or task["lease_expires_at"] is None
        or task["lease_expires_at"] <= now
        or task["deletion_requested_at"] is not None
        or task["deleted_at"] is not None
        or user["disabled_at"] is not None
    ):
        raise ConflictError("LEASE_EXPIRED", "任务租约已失效，禁止写入。")


def record_audit(connection, task: dict, reason: str, result: str, now, *, event_type: str = "TASK_STATE", retention_class: str = "TASK_30D", actor_id=None) -> None:
    connection.execute(
        "INSERT INTO audit_events (actor_user_id, target_user_id, task_id, event_type, reason_code, result, retention_class, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (actor_id, task["user_id"], task["id"], event_type, reason, result, retention_class, now),
    )


def _retry_block_reason(connection, task: dict) -> str | None:
    if not model_provider_service.is_task_model_enabled(connection, task):
        return "MODEL_DISABLED"
    pending = connection.execute(
        """SELECT 1 FROM model_calls WHERE task_id=%s AND user_id=%s
           AND execution_phase IN ('ASR_SUBMITTING', 'ASR_WAITING', 'SUMMARY_SUBMITTING') LIMIT 1""",
        (task["id"], task["user_id"]),
    ).fetchone()
    return "MODEL_REQUEST_UNCONFIRMED" if pending else None


def _asr_used(connection, task: dict) -> bool:
    mode = task.get("evidence_mode")
    if mode == "PLATFORM_SUBTITLES":
        return False
    if mode == "AUDIO_ONLY":
        return True
    if task.get("transcript"):
        return True
    asr_call = connection.execute(
        """SELECT 1 FROM model_calls WHERE task_id=%s
           AND (asr_provider_task_id IS NOT NULL OR execution_phase IN ('ASR_SUBMITTING', 'ASR_WAITING', 'ASR_COMPLETE'))
           LIMIT 1""",
        (task["id"],),
    ).fetchone()
    if asr_call:
        return True
    assets = connection.execute(
        "SELECT asset_kind, has_audio FROM media_assets WHERE task_id=%s",
        (task["id"],),
    ).fetchall()
    if task.get("source_type") == "URL" and any(a["asset_kind"] == "SUBTITLES" for a in assets):
        return False
    original = next((a for a in assets if a["asset_kind"] == "ORIGINAL"), None)
    return bool(original and original.get("has_audio") is True)


def serialize_task(connection, task: dict, user: dict, now) -> dict:
    cooldown = max(0, math.ceil((task["cooldown_until"] - now).total_seconds())) if task["cooldown_until"] else 0
    reason = (
        "TERMINAL"
        if task["status"] in ("SUCCEEDED", "CANCELLED")
        else "NOT_FAILED"
        if task["status"] != "FAILED"
        else "RETRY_LIMIT"
        if task["retry_count"] >= 20
        else "COOLDOWN"
        if cooldown
        else _retry_block_reason(connection, task)
    )
    events = {r["event_type"] for r in connection.execute("SELECT event_type FROM quota_events WHERE task_id=%s", (task["id"],)).fetchall()}
    latest_retry = connection.execute("SELECT max(accepted_at) AS at FROM retry_events WHERE task_id=%s", (task["id"],)).fetchone()["at"]
    queued_at = max(task["submitted_at"], latest_retry) if latest_retry else task["submitted_at"]
    refund = (
        "UNLIMITED"
        if user["role"] == "ADMIN"
        else "REFUNDED"
        if "REFUND" in events
        else "CHARGED"
        if "SPEND" in events
        else "NOT_CHARGED"
    )
    return {
        "id": str(task["id"]),
        "status": task["status"],
        "stage": task.get("stage") or "QUEUED",
        "filename": task["display_filename"] or task.get("source_url") or "video",
        "source_type": task["source_type"],
        "source_platform": task.get("source_platform"),
        "evidence_mode": task.get("evidence_mode", "FULL_MEDIA"),
        "requested_model": task["requested_model"],
        "requested_model_provider_id": str(task["requested_model_provider_id"]) if task.get("requested_model_provider_id") else None,
        "requested_asr_model": task.get("requested_asr_model"),
        "requested_asr_provider_id": str(task["requested_asr_provider_id"]) if task.get("requested_asr_provider_id") else None,
        "asr_used": _asr_used(connection, task),
        "output_language": task.get("output_language", "zh"),
        "note_style": task.get("note_style", "detailed"),
        "created_at": task["created_at"],
        "submitted_at": task["submitted_at"],
        "started_at": task["started_at"],
        "finished_at": task["finished_at"],
        "retry_count": task["retry_count"],
        "cooldown_seconds": cooldown,
        "retry_allowed": reason is None,
        "retry_reason": reason,
        "failure_category": task["failure_category"],
        "failure_code": task["failure_code"],
        "refund_status": refund,
        "api_fee_warning": task["timeout_retry_count"] >= 4,
        "generation": task["lease_generation"],
        "lease_owner": task["lease_owner"],
        "lease_expires_at": task["lease_expires_at"],
        "duration_seconds": float(task["duration_seconds"]) if task["duration_seconds"] is not None else None,
        "queue_seconds": max(
            0,
            ((task["started_at"] or (task["finished_at"] if task["status"] in ("FAILED", "CANCELLED") else now)) - queued_at).total_seconds(),
        ),
        "processing_seconds": max(0, ((task["finished_at"] or now) - task["started_at"]).total_seconds()) if task["started_at"] else 0,
        "progress_percent": 100 if task["status"] == "SUCCEEDED" else 0 if task["status"] == "QUEUED" else None,
    }


def get_task(task_id: UUID, user_id: UUID) -> dict:
    with database.connect(bounded=True) as connection:
        user, task = lock_user_and_task(connection, task_id, user_id)
        return serialize_task(connection, task, user, quota_service.utcnow())


def list_tasks(user_id: UUID, limit: int = 50, offset: int = 0, filename: str = "") -> list[dict]:
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise AppError("INVALID_PAGINATION", "分页参数无效。", status=422)
    needle = (filename or "").strip().lower()
    with database.connect(bounded=True) as connection:
        user = lock_user(connection, user_id)
        now = quota_service.utcnow()
        if needle:
            rows = connection.execute(
                """SELECT * FROM tasks
                   WHERE user_id=%s AND deletion_requested_at IS NULL AND deleted_at IS NULL
                     AND strpos(lower(COALESCE(display_filename, '')), %s) > 0
                   ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s""",
                (user_id, needle, limit, offset),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT * FROM tasks
                   WHERE user_id=%s AND deletion_requested_at IS NULL AND deleted_at IS NULL
                   ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s""",
                (user_id, limit, offset),
            ).fetchall()
        return [serialize_task(connection, task, user, now) for task in rows]


def cancel_task(task_id: UUID, user_id: UUID) -> dict:
    with database.connect(bounded=True) as connection:
        user, task = lock_user_and_task(connection, task_id, user_id)
        now = quota_service.utcnow()
        if task["status"] in ("SUCCEEDED", "CANCELLED"):
            return serialize_task(connection, task, user, now)
        if task["status"] == "FAILED":
            raise ConflictError("CANNOT_CANCEL_FAILED", "失败任务可重试，当前不能取消。")
        connection.execute(
            """UPDATE tasks
               SET status='CANCELLED', failure_category='USER_CANCELLED', failure_code='USER_CANCELLED',
                   finished_at=%s, lease_owner=NULL, lease_expires_at=NULL, next_retry_at=NULL
               WHERE id=%s""",
            (now, task_id),
        )
        connection.execute(
            """UPDATE task_attempts
               SET status='CANCELLED', failure_category='USER_CANCELLED', failure_code='USER_CANCELLED', finished_at=%s
               WHERE task_id=%s AND status='PROCESSING'""",
            (now, task_id),
        )
        record_audit(connection, task, "USER_CANCELLED", "CANCELLED", now)
        return serialize_task(connection, lock_task(connection, task_id, user_id), user, now)


def request_retry(task_id: UUID, user_id: UUID, request_key: str, source: str = "USER") -> dict:
    try:
        key = str(UUID(str(request_key)))
    except (ValueError, TypeError, AttributeError):
        raise AppError("INVALID_REQUEST_KEY", "重试请求标识无效。", status=422) from None
    with database.connect(bounded=True) as connection:
        user, task = lock_user_and_task(connection, task_id, user_id)
        now = quota_service.utcnow()
        if connection.execute("SELECT id FROM retry_events WHERE task_id=%s AND request_key=%s", (task_id, key)).fetchone():
            return serialize_task(connection, task, user, now)
        if task["retry_count"] >= 20:
            raise ConflictError("RETRY_LIMIT", "已达到累计 20 次重试上限。")
        if task["cooldown_until"] and now < task["cooldown_until"]:
            raise RateLimitError("COOLDOWN", "任务正在冷却，请稍后重试。")
        if task["status"] != "FAILED":
            raise ConflictError("NOT_FAILED", "当前任务状态不允许重试。")
        reason = _retry_block_reason(connection, task)
        if reason == "MODEL_DISABLED":
            raise ConflictError("MODEL_DISABLED", "此任务的处理模型暂未启用。")
        if reason == "MODEL_REQUEST_UNCONFIRMED":
            raise ConflictError("MODEL_REQUEST_UNCONFIRMED", "上次模型调用状态未确认，请联系管理员核对后再重试。")

        recent = connection.execute(
            "SELECT count(*) AS n FROM retry_events WHERE task_id=%s AND accepted_at > %s AND accepted_at <= %s",
            (task_id, now - timedelta(minutes=5), now),
        ).fetchone()["n"]
        triggered = recent >= 4
        level = task["cooldown_level"] + int(triggered)
        until = now + timedelta(minutes=(1, 5, 15, 30)[min(level - 1, 3)]) if triggered else None
        timeout_count = task["timeout_retry_count"] + int(task["failure_category"] == "EXTERNAL_TIMEOUT")
        connection.execute(
            "INSERT INTO retry_events (task_id, user_id, request_key, source, accepted_at, cooldown_triggered) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (task_id, user_id, key, source, now, triggered),
        )
        connection.execute(
            """UPDATE tasks
               SET status='QUEUED', stage='QUEUED', retry_count=retry_count+1, cooldown_level=%s,
                   cooldown_until=%s, next_retry_at=%s, timeout_retry_count=%s,
                   failure_category=NULL, failure_code=NULL, started_at=NULL, finished_at=NULL
               WHERE id=%s""",
            (level, until, until, timeout_count, task_id),
        )
        record_audit(connection, task, "RETRY_" + source, "QUEUED", now)
        return serialize_task(connection, lock_task(connection, task_id, user_id), user, now)


def finish_locked_attempt(connection, user: dict, task: dict, now, category: str | None = None, failure_code: str | None = None) -> dict:
    task_id = task["id"]
    generation = task["lease_generation"]
    if category is not None and (not isinstance(category, str) or category not in CATEGORIES):
        category = "UNKNOWN"
    status = "CANCELLED" if category == "USER_CANCELLED" else "FAILED" if category is not None else "SUCCEEDED"
    stage = "COMPLETED" if status == "SUCCEEDED" else task.get("stage") or "QUEUED"
    code = failure_code if isinstance(failure_code, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,63}", failure_code) else category
    if category in REFUNDABLE:
        quota_service.refund_credit_if_spent(connection, user, task_id, now)
    connection.execute(
        """UPDATE tasks
           SET status=%s, stage=%s, failure_category=%s, failure_code=%s, finished_at=%s,
               lease_owner=NULL, lease_expires_at=NULL
           WHERE id=%s""",
        (status, stage, category, code, now, task_id),
    )
    connection.execute(
        """UPDATE task_attempts
           SET status=%s, failure_category=%s, failure_code=%s, finished_at=%s
           WHERE task_id=%s AND lease_generation=%s AND status='PROCESSING'""",
        (status, category, code, now, task_id, generation),
    )
    record_audit(connection, task, category or "OUTPUT_VALIDATED", status, now)
    return serialize_task(connection, lock_task(connection, task_id, user["id"]), user, now)


def _finish(task_id, generation: int, category: str | None = None, failure_code: str | None = None, owner: str | None = None) -> dict:
    with database.connect(bounded=True) as connection:
        user, task = lock_user_and_task(connection, task_id)
        now = quota_service.utcnow()
        if task["lease_generation"] != generation:
            raise ConflictError("LEASE_EXPIRED", "处理尝试已失效。")
        if task["status"] in ("FAILED", "CANCELLED", "SUCCEEDED"):
            return serialize_task(connection, task, user, now)
        assert_lease_fence(task, user, generation, owner, now)
        return finish_locked_attempt(connection, user, task, now, category, failure_code)


def fail_task(task_id, generation: int, category: str = "UNKNOWN", failure_code: str | None = None, owner: str | None = None) -> dict:
    return _finish(task_id, generation, category or "UNKNOWN", failure_code, owner)


def succeed_task(task_id, generation: int, owner: str | None = None) -> dict:
    return _finish(task_id, generation, owner=owner)


def list_admin_tasks(actor_id: UUID, actor_role: str, source_ip: str, *, task_id: str = "", limit: int = 50, offset: int = 0) -> list[dict]:
    if actor_role != "ADMIN":
        raise AppError("ADMIN_REQUIRED", "Administrator required", status=403)
    settings = get_settings()
    value = task_id.strip().lower()
    exact = None
    if len(value) == 36:
        try:
            candidate = UUID(value)
            if str(candidate) == value:
                exact = candidate
        except ValueError:
            pass
    with database.connect(bounded=True) as connection:
        if value:
            keys = [
                ("admin_search_actor", security.subject_digest(str(actor_id)), settings.admin_search_actor_limit),
                ("admin_search_source", security.subject_digest(source_ip), settings.admin_search_source_limit),
            ]
            wait = security.enforce_fixed_window_rate(connection, keys, window_seconds=60)
            if wait:
                raise RateLimitError("RATE_LIMITED", "Please try again later", retry_after=wait)

        rows = connection.execute(
            """SELECT t.id, t.user_id, t.source_type, t.source_platform, t.status, t.stage,
                      t.created_at, t.submitted_at, t.started_at, t.finished_at,
                      t.failure_category, t.failure_code, t.retry_count, u.credits_available, u.role,
                      EXTRACT(EPOCH FROM (COALESCE(t.started_at, t.finished_at, now())
                          - GREATEST(t.submitted_at, COALESCE((SELECT max(r.accepted_at) FROM retry_events r WHERE r.task_id=t.id), t.submitted_at)))) AS queue_seconds,
                      CASE WHEN t.started_at IS NOT NULL THEN EXTRACT(EPOCH FROM (COALESCE(t.finished_at, now()) - t.started_at)) END AS processing_seconds
               FROM tasks t JOIN users u ON u.id = t.user_id
               WHERE t.deletion_requested_at IS NULL AND t.deleted_at IS NULL
                 AND ((%s::uuid IS NOT NULL AND t.id = %s::uuid)
                      OR (%s::uuid IS NULL AND (%s = '' OR strpos(t.id::text, %s) > 0)))
               ORDER BY t.submitted_at DESC, t.id DESC
               LIMIT %s OFFSET %s""",
            (exact, exact, exact, value, value, limit, offset),
        ).fetchall()
        if rows:
            tids = [r["id"] for r in rows]

            def group(query: str) -> dict:
                grouped = {tid: [] for tid in tids}
                for item in connection.execute(query, (tids,)).fetchall():
                    tid = item.pop("task_id")
                    grouped[tid].append(item)
                return grouped

            retries = group("SELECT task_id, source, accepted_at, cooldown_triggered FROM retry_events WHERE task_id=ANY(%s) ORDER BY accepted_at, id")
            quotas = group("SELECT task_id, event_type, delta, created_at FROM quota_events WHERE task_id=ANY(%s) ORDER BY created_at, id")
            calls = group(
                "SELECT task_id, status, model_version, adapter_version, prompt_version, "
                "input_tokens, output_tokens, cached_tokens, estimated_cost, currency, "
                "error_category, diagnostic_reason, created_at, finished_at "
                "FROM model_calls WHERE task_id=ANY(%s) ORDER BY created_at, id"
            )
        else:
            retries = quotas = calls = {}
        credit_limit = settings.user_credit_limit
        for row in rows:
            row["queue_seconds"] = max(0.0, float(row["queue_seconds"] or 0.0))
            if row["processing_seconds"] is not None:
                row["processing_seconds"] = max(0.0, float(row["processing_seconds"]))
            row["quota_unlimited"] = row.pop("role") == "ADMIN"
            row["credits_available"] = None if row["quota_unlimited"] else min(row["credits_available"], credit_limit)
            row["retry_records"] = retries[row["id"]]
            row["quota_events"] = quotas[row["id"]]
            row["model_calls"] = calls[row["id"]]
        return rows
