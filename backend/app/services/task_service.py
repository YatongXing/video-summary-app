"""Task lifecycle service: metadata, bulk listing, cancellation, retry, and admin queries."""

from __future__ import annotations

from datetime import timedelta
import math
import re
from uuid import UUID

from app.core import database, security
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, InputError, NotFoundError, RateLimitError
from app.services import model_provider_service, quota_service

REFUNDABLE = frozenset({"INTERNAL", "EXTERNAL_TIMEOUT", "EXTERNAL_RATE_LIMIT", "EXTERNAL_UNAVAILABLE", "UNKNOWN"})
CATEGORIES = REFUNDABLE | {"USER_INPUT", "USER_CANCELLED"}
MAX_QUEUED_TASKS_PER_USER = 10


def enforce_user_queued_cap(connection, user_row: dict | None) -> None:
    if user_row is None or user_row.get("role") == "ADMIN":
        return
    queued_count = int(
        connection.execute(
            """SELECT count(*) AS n FROM tasks
               WHERE user_id = %s
                 AND status = 'QUEUED'
                 AND deletion_requested_at IS NULL
                 AND deleted_at IS NULL""",
            (user_row["id"],),
        ).fetchone()["n"]
    )
    if queued_count >= MAX_QUEUED_TASKS_PER_USER:
        raise RateLimitError(
            "TOO_MANY_QUEUED_TASKS",
            f"当前排队任务已达上限（{MAX_QUEUED_TASKS_PER_USER} 个），请等待部分任务完成后再提交。",
            retry_after=60,
        )


def lock_user(connection, user_id) -> dict:
    row = connection.execute("SELECT * FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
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


def _retry_backoff_seconds(next_retry_count: int) -> int:
    """0s for the first 3 retries; exponential backoff (30s..300s) from the 4th retry onward."""
    if next_retry_count < 4:
        return 0
    return min(300, 30 * (2 ** (next_retry_count - 4)))


def _asr_used_from_preloaded(task: dict, has_asr_call: bool, has_audio_asset: bool) -> bool:
    mode = task.get("evidence_mode")
    if mode == "PLATFORM_SUBTITLES":
        return False
    if mode == "AUDIO_ONLY":
        return True
    if task.get("transcript"):
        return True
    if has_asr_call:
        return True
    return has_audio_asset


def _model_enabled_from_available(task: dict, enabled_by_provider: dict[str, set[str]]) -> bool:
    pid = task.get("requested_model_provider_id")
    if pid is None:
        return False
    model_id = task.get("requested_model")
    return model_id in enabled_by_provider.get(str(pid), set())


def _load_task_relations(connection, tasks: list[dict], user: dict) -> dict:
    if not tasks:
        return {
            "quota_events": {},
            "credit_ledger_keys": {},
            "asr_calls": set(),
            "audio_assets": set(),
            "original_media_registered": set(),
            "enabled_video_models": {},
        }
    tids = [t["id"] for t in tasks]

    quota_map: dict = {tid: set() for tid in tids}
    for row in connection.execute(
        "SELECT task_id, event_type FROM quota_events WHERE task_id = ANY(%s)",
        (tids,),
    ).fetchall():
        quota_map[row["task_id"]].add(row["event_type"])

    ledger_keys: dict = {tid: set() for tid in tids}
    for row in connection.execute(
        "SELECT task_id, event_key FROM credit_ledger WHERE task_id = ANY(%s)",
        (tids,),
    ).fetchall():
        ledger_keys[row["task_id"]].add(row["event_key"])

    asr_calls: set = set()
    for row in connection.execute(
        """SELECT DISTINCT task_id FROM model_calls
           WHERE task_id = ANY(%s)
             AND (asr_provider_task_id IS NOT NULL
                  OR execution_phase IN ('ASR_SUBMITTING', 'ASR_WAITING', 'ASR_COMPLETE'))""",
        (tids,),
    ).fetchall():
        asr_calls.add(row["task_id"])

    audio_assets: set = set()
    for row in connection.execute(
        """SELECT DISTINCT task_id FROM media_assets
           WHERE task_id = ANY(%s) AND asset_kind = 'ORIGINAL' AND has_audio = true""",
        (tids,),
    ).fetchall():
        audio_assets.add(row["task_id"])

    original_media_registered: set = set()
    for row in connection.execute(
        """SELECT DISTINCT task_id FROM media_assets
           WHERE task_id = ANY(%s) AND asset_kind = 'ORIGINAL' AND cleanup_state = 'REGISTERED'""",
        (tids,),
    ).fetchall():
        original_media_registered.add(row["task_id"])

    available = model_provider_service.available_models_from_connection(connection, user["id"], user["role"])
    enabled_video_models = {
        g["provider_id"]: set(g["models"]) for g in available["video"]["providers"]
    }
    return {
        "quota_events": quota_map,
        "credit_ledger_keys": ledger_keys,
        "asr_calls": asr_calls,
        "audio_assets": audio_assets,
        "original_media_registered": original_media_registered,
        "enabled_video_models": enabled_video_models,
    }


def serialize_task(connection, task: dict, user: dict, now, *, preloaded: dict | None = None) -> dict:
    settings = get_settings()
    if preloaded is None:
        preloaded = _load_task_relations(connection, [task], user)
    tid = task["id"]
    cooldown = max(0, math.ceil((task["cooldown_until"] - now).total_seconds())) if task["cooldown_until"] else 0
    model_ok = _model_enabled_from_available(task, preloaded["enabled_video_models"])
    reason = (
        "TERMINAL"
        if task["status"] in ("SUCCEEDED", "CANCELLED")
        else "NOT_FAILED"
        if task["status"] != "FAILED"
        else "RETRY_LIMIT"
        if task["retry_count"] >= settings.task_max_retries
        else "COOLDOWN"
        if cooldown
        else "MEDIA_EXPIRED"
        if task["source_type"] == "LOCAL" and tid not in preloaded.get("original_media_registered", set())
        else None
        if model_ok
        else "MODEL_DISABLED"
    )
    events = preloaded["quota_events"].get(tid, set())
    ledger_keys = preloaded.get("credit_ledger_keys", {}).get(tid, set())
    spend_key = quota_service.spend_event_key(tid, task["retry_count"])
    spend_upgrade_key = f"{spend_key}:upgrade"
    refund_key = quota_service.refund_event_key(tid, task["retry_count"])
    refund = (
        "UNLIMITED"
        if user["role"] == "ADMIN"
        else "REFUNDED"
        if refund_key in ledger_keys
        else "CHARGED"
        if (spend_key in ledger_keys or spend_upgrade_key in ledger_keys)
        else "REFUNDED"
        if "REFUND" in events
        else "CHARGED"
        if "SPEND" in events
        else "NOT_CHARGED"
    )
    queued_at = task["submitted_at"]
    return {
        "id": str(tid),
        "status": task["status"],
        "stage": task.get("stage") or "QUEUED",
        "filename": task["display_filename"] or task.get("source_url") or "video",
        "source_type": task["source_type"],
        "source_platform": task.get("source_platform"),
        "evidence_mode": task.get("evidence_mode", "FULL_MEDIA"),
        "combine_visual": bool(task.get("combine_visual", False)),
        "requested_model": task["requested_model"],
        "requested_model_provider_id": str(task["requested_model_provider_id"]) if task.get("requested_model_provider_id") else None,
        "requested_asr_model": task.get("requested_asr_model"),
        "requested_asr_provider_id": str(task["requested_asr_provider_id"]) if task.get("requested_asr_provider_id") else None,
        "asr_used": _asr_used_from_preloaded(task, tid in preloaded["asr_calls"], tid in preloaded["audio_assets"]),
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
        "billing_bucket": task.get("billing_bucket") or "NONE",
        "billing_amount": int(task.get("billing_amount") or 0),
        "refund_status": refund,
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
        preloaded = _load_task_relations(connection, rows, user)
        return [serialize_task(connection, task, user, now, preloaded=preloaded) for task in rows]


def cancel_task(task_id: UUID, user_id: UUID) -> dict:
    with database.connect(bounded=True) as connection:
        user, task = lock_user_and_task(connection, task_id, user_id)
        now = quota_service.utcnow()
        if task["status"] in ("SUCCEEDED", "CANCELLED"):
            return serialize_task(connection, task, user, now)
        if task["status"] == "FAILED":
            raise ConflictError("CANNOT_CANCEL_FAILED", "失败任务可重试，当前不能取消。")
        quota_service.refund_task_credits(connection, task, reason="USER_CANCELLED")
        connection.execute(
            """UPDATE tasks
               SET status='CANCELLED', failure_category='USER_CANCELLED', failure_code='USER_CANCELLED',
                   finished_at=%s, lease_owner=NULL, lease_expires_at=NULL, cooldown_until=NULL
               WHERE id=%s""",
            (now, task_id),
        )
        connection.execute(
            """UPDATE task_attempts
               SET status='CANCELLED', failure_category='USER_CANCELLED', failure_code='USER_CANCELLED', finished_at=%s
               WHERE task_id=%s AND status='PROCESSING'""",
            (now, task_id),
        )
        return serialize_task(connection, lock_task(connection, task_id, user_id), user, now)


def request_retry(task_id: UUID, user_id: UUID) -> dict:
    settings = get_settings()
    with database.connect(bounded=True) as connection:
        user, task = lock_user_and_task(connection, task_id, user_id)
        now = quota_service.utcnow()
        if task["retry_count"] >= settings.task_max_retries:
            raise ConflictError("RETRY_LIMIT", f"已达到累计 {settings.task_max_retries} 次重试上限。")
        if task["cooldown_until"] and now < task["cooldown_until"]:
            raise RateLimitError("COOLDOWN", "任务正在冷却，请稍后重试。")
        if task["status"] != "FAILED":
            raise ConflictError("NOT_FAILED", "当前任务状态不允许重试。")
        enforce_user_queued_cap(connection, user)
        if task["source_type"] == "LOCAL":
            has_media = connection.execute(
                """SELECT 1 FROM media_assets
                   WHERE task_id = %s AND asset_kind = 'ORIGINAL' AND cleanup_state = 'REGISTERED'
                   LIMIT 1""",
                (task_id,),
            ).fetchone()
            if has_media is None:
                raise ConflictError("MEDIA_EXPIRED", "原始视频文件已过保留期并被清理，请重新上传。")
        if task.get("requested_model_provider_id") is None or (
            task.get("requested_asr_model") and task.get("requested_asr_provider_id") is None
        ):
            raise ConflictError("MODEL_DISABLED", "原任务绑定的模型供应商已被删除或停用，请重新提交任务。")
        if not model_provider_service.is_task_model_enabled(connection, task):
            raise ConflictError("MODEL_DISABLED", "此任务的处理模型暂未启用。")

        try:
            _resolved_model, resolved_model_pid = model_provider_service.validate_user_model_choice(
                connection,
                user_id,
                user["role"],
                "video",
                task["requested_model"],
                str(task["requested_model_provider_id"]) if task.get("requested_model_provider_id") else None,
            )
            if task.get("requested_asr_model"):
                _resolved_asr, resolved_asr_pid = model_provider_service.validate_user_model_choice(
                    connection,
                    user_id,
                    user["role"],
                    "asr",
                    task["requested_asr_model"],
                    str(task["requested_asr_provider_id"]) if task.get("requested_asr_provider_id") else None,
                    optional=False,
                )
            else:
                resolved_asr_pid = None
        except InputError:
            raise ConflictError("MODEL_DISABLED", "此任务的处理模型暂未启用。") from None

        next_retry_count = task["retry_count"] + 1
        uses_global = quota_service.uses_global_provider(
            connection,
            resolved_model_pid,
            resolved_asr_pid,
        )
        was_trial_duration_exceeded = task.get("failure_code") == "TRIAL_DURATION_EXCEEDED"
        if uses_global and user["role"] != "ADMIN" and int(user.get("paid_credits") or 0) <= 0:
            if was_trial_duration_exceeded:
                minutes = max(1, settings.trial_max_duration_seconds // 60)
                raise ConflictError(
                    "TRIAL_DURATION_EXCEEDED",
                    f"体验额度仅支持 {minutes} 分钟以内的视频，请充值积分或使用自带 API Key。",
                )
            quota_service.enforce_trial_recent_fail_limit(connection, user_id)
        duration = float(task["duration_seconds"]) if task.get("duration_seconds") is not None else None
        billing_bucket, billing_amount = quota_service.charge_for_task_enqueue(
            connection,
            user_id,
            task_id,
            uses_global=uses_global,
            duration_seconds=duration,
            retry_count=next_retry_count,
            prefer_paid=was_trial_duration_exceeded,
        )
        backoff = _retry_backoff_seconds(next_retry_count)
        cooldown_until = now + timedelta(seconds=backoff) if backoff > 0 else None
        connection.execute(
            """UPDATE tasks
               SET status='QUEUED', stage='QUEUED', retry_count=%s,
                   cooldown_until=%s, failure_category=NULL, failure_code=NULL,
                   requested_model_provider_id=%s, requested_asr_provider_id=%s,
                   billing_bucket=%s, billing_amount=%s,
                   submitted_at=%s, started_at=NULL, finished_at=NULL
               WHERE id=%s""",
            (
                next_retry_count,
                cooldown_until,
                resolved_model_pid,
                resolved_asr_pid,
                billing_bucket,
                billing_amount,
                now,
                task_id,
            ),
        )
        return serialize_task(connection, lock_task(connection, task_id, user_id), user, now)


def finish_locked_attempt(connection, user: dict, task: dict, now, category: str | None = None, failure_code: str | None = None) -> dict:
    task_id = task["id"]
    generation = task["lease_generation"]
    if category is not None and (not isinstance(category, str) or category not in CATEGORIES):
        category = "UNKNOWN"
    status = "CANCELLED" if category == "USER_CANCELLED" else "FAILED" if category is not None else "SUCCEEDED"
    stage = "COMPLETED" if status == "SUCCEEDED" else task.get("stage") or "QUEUED"
    code = failure_code if isinstance(failure_code, str) and re.fullmatch("[A-Z][A-Z0-9_]{0,63}", failure_code) else category
    if status in ("FAILED", "CANCELLED"):
        refunded = quota_service.refund_task_credits(connection, task, reason=code or category or "")
        if not refunded and category in REFUNDABLE and (task.get("billing_bucket") or "NONE") == "NONE":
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
                      t.billing_bucket, t.billing_amount,
                      t.created_at, t.submitted_at, t.started_at, t.finished_at,
                      t.failure_category, t.failure_code, t.retry_count,
                      u.credits_available, u.trial_credits, u.paid_credits, u.role,
                      EXTRACT(EPOCH FROM (COALESCE(t.started_at, t.finished_at, now()) - t.submitted_at)) AS queue_seconds,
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

            quotas = group("SELECT task_id, event_type, delta, created_at FROM quota_events WHERE task_id=ANY(%s) ORDER BY created_at, id")
            credits = group(
                "SELECT task_id, event_type, delta, bucket, meta, created_at "
                "FROM credit_ledger WHERE task_id=ANY(%s) ORDER BY created_at, id"
            )
            calls = group(
                "SELECT task_id, status, model_version, execution_phase, asr_provider_task_id, "
                "input_tokens, output_tokens, cached_tokens, error_category, diagnostic_reason, "
                "created_at, finished_at "
                "FROM model_calls WHERE task_id=ANY(%s) ORDER BY created_at, id"
            )
        else:
            quotas = credits = calls = {}
        credit_limit = settings.user_credit_limit
        for row in rows:
            row["queue_seconds"] = max(0.0, float(row["queue_seconds"] or 0.0))
            if row["processing_seconds"] is not None:
                row["processing_seconds"] = max(0.0, float(row["processing_seconds"]))
            row["quota_unlimited"] = row.pop("role") == "ADMIN"
            row["credits_available"] = None if row["quota_unlimited"] else min(row["credits_available"], credit_limit)
            row["quota_events"] = quotas[row["id"]]
            row["credit_events"] = credits[row["id"]]
            row["model_calls"] = calls[row["id"]]
        return rows
