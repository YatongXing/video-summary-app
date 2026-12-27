"""Configurable user credit quota management (spend, refund, time-based recovery)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from uuid import UUID

from psycopg.types.json import Jsonb

from app.core import database
from app.core.config import get_settings
from app.core.errors import AppError, NotFoundError, RateLimitError

TRIAL_RECENT_FAIL_WINDOW_MINUTES = 10
TRIAL_RECENT_FAIL_LIMIT = 3


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def spend_event_key(task_id, retry_count: int = 0) -> str:
    n = int(retry_count or 0)
    return f"spend:{task_id}" if n == 0 else f"spend:{task_id}:r{n}"


def refund_event_key(task_id, retry_count: int = 0) -> str:
    n = int(retry_count or 0)
    return f"refund:{task_id}" if n == 0 else f"refund:{task_id}:r{n}"


def uses_global_provider(connection, model_provider_id, asr_provider_id) -> bool:
    """Return True if either the selected video or ASR provider has scope='global'."""
    ids: list[UUID] = []
    for pid in (model_provider_id, asr_provider_id):
        if pid is None:
            continue
        if isinstance(pid, UUID):
            ids.append(pid)
        else:
            raw = str(pid).strip()
            if raw:
                ids.append(UUID(raw))
    if not ids:
        return False
    row = connection.execute(
        "SELECT 1 FROM model_providers WHERE id = ANY(%s::uuid[]) AND scope = 'global' LIMIT 1",
        (ids,),
    ).fetchone()
    return row is not None


def enforce_trial_recent_fail_limit(connection, user_id) -> None:
    """Block repeated trial abuse using append-only task_attempts history (cannot be erased by retries)."""
    fail_cutoff = utcnow() - timedelta(minutes=TRIAL_RECENT_FAIL_WINDOW_MINUTES)
    recent_fails = int(
        connection.execute(
            """SELECT count(*) AS n
               FROM task_attempts ta
               JOIN tasks t ON t.id = ta.task_id
               WHERE ta.user_id = %s
                 AND ta.status = 'FAILED'
                 AND ta.failure_category = 'USER_INPUT'
                 AND ta.finished_at >= %s
                 AND (t.billing_bucket = 'TRIAL' OR ta.failure_code = 'TRIAL_DURATION_EXCEEDED')""",
            (user_id, fail_cutoff),
        ).fetchone()["n"]
    )
    if recent_fails >= TRIAL_RECENT_FAIL_LIMIT:
        raise RateLimitError(
            "TRIAL_RATE_LIMITED",
            "体验任务近期校验失败次数过多，请稍后再试或使用自带 API Key。",
            retry_after=TRIAL_RECENT_FAIL_WINDOW_MINUTES * 60,
        )


def check_enqueue_eligibility(
    user: dict,
    *,
    uses_global: bool,
    duration_seconds: float | None,
    prefer_paid: bool = False,
) -> str:
    """Determine billing bucket ('NONE', 'TRIAL', 'PAID') or raise 402/403 before upload/enqueue."""
    if not uses_global or user.get("role") == "ADMIN":
        return "NONE"
    settings = get_settings()
    if settings.email_verification_required and user.get("email_verified_at") is None:
        raise AppError("EMAIL_NOT_VERIFIED", "请先验证邮箱后再使用平台模型。", status=403)
    trial_credits = int(user.get("trial_credits") or 0)
    paid_credits = int(user.get("paid_credits") or 0)
    if prefer_paid and paid_credits > 0:
        return "PAID"
    trial_allowed_by_duration = duration_seconds is None or duration_seconds <= settings.trial_max_duration_seconds
    if trial_allowed_by_duration and trial_credits > 0:
        return "TRIAL"
    if paid_credits > 0:
        return "PAID"
    if trial_credits > 0 and duration_seconds is not None and duration_seconds > settings.trial_max_duration_seconds:
        minutes = max(1, settings.trial_max_duration_seconds // 60)
        raise AppError(
            "TRIAL_DURATION_EXCEEDED",
            f"体验额度仅支持 {minutes} 分钟以内的视频，请使用自带 API Key 或充值积分。",
            status=403,
        )
    raise AppError("INSUFFICIENT_CREDITS", "积分不足，请兑换积分或使用自带 API Key。", status=402)


def charge_for_task_enqueue(
    connection,
    user_id,
    task_id,
    *,
    uses_global: bool,
    duration_seconds: float | None,
    retry_count: int = 0,
    prefer_paid: bool = False,
) -> tuple[str, int]:
    """Atomically reserve/spend 1 credit (trial-first unless prefer_paid) inside the caller's DB transaction."""
    if not uses_global:
        return ("NONE", 0)
    user = connection.execute(
        "SELECT id, role, email_verified_at, trial_credits, paid_credits FROM users WHERE id = %s FOR UPDATE",
        (user_id,),
    ).fetchone()
    if user is None:
        raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")
    bucket = check_enqueue_eligibility(
        user,
        uses_global=uses_global,
        duration_seconds=duration_seconds,
        prefer_paid=prefer_paid,
    )
    if bucket == "NONE":
        return ("NONE", 0)

    event_key = spend_event_key(task_id, retry_count)
    event_type = "SPEND_TRIAL" if bucket == "TRIAL" else "SPEND_PAID"
    col = "trial_credits" if bucket == "TRIAL" else "paid_credits"
    inserted = connection.execute(
        """INSERT INTO credit_ledger (user_id, task_id, event_key, event_type, delta, bucket, meta)
           VALUES (%s, %s, %s, %s, -1, %s, %s)
           ON CONFLICT (event_key) DO NOTHING
           RETURNING id""",
        (user_id, task_id, event_key, event_type, bucket, Jsonb({"retry_count": int(retry_count or 0)})),
    ).fetchone()
    if inserted is not None:
        connection.execute(
            f"UPDATE users SET {col} = {col} - 1, updated_at = now() WHERE id = %s",
            (user_id,),
        )
    return (bucket, 1)


def upgrade_trial_task_to_paid(connection, task: dict) -> bool:
    """Atomically swap an active TRIAL charge to PAID when a dual-balance user exceeds trial limits."""
    if (task.get("billing_bucket") or "NONE") != "TRIAL":
        return False
    task_id = task["id"]
    user_id = task["user_id"]
    retry_count = int(task.get("retry_count") or 0)
    user = connection.execute(
        "SELECT id, paid_credits FROM users WHERE id = %s FOR UPDATE",
        (user_id,),
    ).fetchone()
    if user is None:
        return False

    suffix = "" if retry_count == 0 else f":r{retry_count}"
    spend_upgrade_key = f"spend:{task_id}{suffix}:upgrade"
    refund_upgrade_key = f"refund:{task_id}{suffix}:upgrade"
    already_upgraded = connection.execute(
        "SELECT 1 FROM credit_ledger WHERE event_key = %s",
        (spend_upgrade_key,),
    ).fetchone()
    if already_upgraded is not None:
        return True
    if int(user.get("paid_credits") or 0) <= 0:
        return False
    meta = Jsonb({"retry_count": retry_count, "reason": "TRIAL_UPGRADE_TO_PAID"})

    spent = connection.execute(
        """INSERT INTO credit_ledger (user_id, task_id, event_key, event_type, delta, bucket, meta)
           VALUES (%s, %s, %s, 'SPEND_PAID', -1, 'PAID', %s)
           ON CONFLICT (event_key) DO NOTHING
           RETURNING id""",
        (user_id, task_id, spend_upgrade_key, meta),
    ).fetchone()
    if spent is None:
        return True

    refunded = connection.execute(
        """INSERT INTO credit_ledger (user_id, task_id, event_key, event_type, delta, bucket, meta)
           VALUES (%s, %s, %s, 'REFUND_TRIAL', 1, 'TRIAL', %s)
           ON CONFLICT (event_key) DO NOTHING
           RETURNING id""",
        (user_id, task_id, refund_upgrade_key, meta),
    ).fetchone()
    connection.execute(
        "UPDATE users SET paid_credits = paid_credits - 1, updated_at = now() WHERE id = %s",
        (user_id,),
    )
    if refunded is not None:
        connection.execute(
            "UPDATE users SET trial_credits = trial_credits + 1, updated_at = now() WHERE id = %s",
            (user_id,),
        )
    connection.execute(
        "UPDATE tasks SET billing_bucket = 'PAID', billing_amount = 1 WHERE id = %s",
        (task_id,),
    )
    return True


def refund_task_credits(connection, task: dict, *, reason: str = "") -> bool:
    """Idempotently refund a task's reserved/spent credit back to its exact original bucket."""
    bucket = task.get("billing_bucket") or "NONE"
    amount = int(task.get("billing_amount") or 0)
    if bucket not in ("TRIAL", "PAID") or amount <= 0:
        return False
    retry_count = int(task.get("retry_count") or 0)
    task_id = task["id"]
    user_id = task["user_id"]
    event_key = refund_event_key(task_id, retry_count)
    event_type = "REFUND_TRIAL" if bucket == "TRIAL" else "REFUND_PAID"
    col = "trial_credits" if bucket == "TRIAL" else "paid_credits"
    meta = {"reason": reason[:120]} if reason else {}
    inserted = connection.execute(
        """INSERT INTO credit_ledger (user_id, task_id, event_key, event_type, delta, bucket, meta)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (event_key) DO NOTHING
           RETURNING id""",
        (user_id, task_id, event_key, event_type, amount, bucket, Jsonb(meta)),
    ).fetchone()
    if inserted is None:
        return False
    connection.execute(
        f"UPDATE users SET {col} = {col} + %s, updated_at = now() WHERE id = %s",
        (amount, user_id),
    )
    return True


def save_user_quota(connection, user: dict, now: datetime) -> None:
    connection.execute(
        "UPDATE users SET credits_available=%s, recovery_started_at=%s, updated_at=%s WHERE id=%s",
        (user["credits_available"], user["recovery_started_at"], now, user["id"]),
    )


def recover_credits(connection, user: dict, now: datetime) -> None:
    if user["role"] == "ADMIN":
        return
    settings = get_settings()
    credit_limit = settings.user_credit_limit
    window = timedelta(seconds=settings.user_credit_recovery_seconds)
    if user["credits_available"] >= credit_limit:
        user["credits_available"] = credit_limit
        user["recovery_started_at"] = None
    elif user["recovery_started_at"] is None:
        user["recovery_started_at"] = now
    else:
        anchor = user["recovery_started_at"]
        due = max(0, int((now - anchor) // window))
        for step in range(1, min(due, credit_limit - user["credits_available"]) + 1):
            boundary = anchor + window * step
            inserted = connection.execute(
                "INSERT INTO quota_events (user_id, event_key, event_type, delta, created_at) "
                "VALUES (%s, %s, 'RECOVER', 1, %s) ON CONFLICT DO NOTHING RETURNING id",
                (user["id"], f"recover:{user['id']}:{boundary.isoformat()}", boundary),
            ).fetchone()
            if inserted:
                user["credits_available"] += 1
        if user["credits_available"] >= credit_limit:
            user["credits_available"] = credit_limit
            user["recovery_started_at"] = None
        elif due:
            user["recovery_started_at"] = anchor + window * due
    save_user_quota(connection, user, now)


def spend_credit_if_needed(connection, user: dict, task_id, now: datetime) -> bool:
    """Spend 1 credit for non-ADMIN users if not already spent. Return True if allowed."""
    if user["role"] == "ADMIN":
        return True
    spent = connection.execute(
        "SELECT id FROM quota_events WHERE task_id=%s AND event_type='SPEND'",
        (task_id,),
    ).fetchone()
    if spent:
        return True
    if user["credits_available"] <= 0:
        return False
    connection.execute(
        "INSERT INTO quota_events (user_id, task_id, event_key, event_type, delta, created_at) "
        "VALUES (%s, %s, %s, 'SPEND', -1, %s)",
        (user["id"], task_id, f"spend:{task_id}", now),
    )
    user["credits_available"] -= 1
    if user["recovery_started_at"] is None:
        user["recovery_started_at"] = now
    save_user_quota(connection, user, now)
    return True


def refund_credit_if_spent(connection, user: dict, task_id, now: datetime) -> None:
    if user["role"] == "ADMIN":
        return
    recover_credits(connection, user, now)
    spent = connection.execute(
        "SELECT id FROM quota_events WHERE task_id=%s AND event_type='SPEND'",
        (task_id,),
    ).fetchone()
    if not spent:
        return
    inserted = connection.execute(
        "INSERT INTO quota_events (user_id, task_id, event_key, event_type, delta, created_at) "
        "VALUES (%s, %s, %s, 'REFUND', 1, %s) ON CONFLICT DO NOTHING RETURNING id",
        (user["id"], task_id, f"refund:{task_id}", now),
    ).fetchone()
    if inserted:
        credit_limit = get_settings().user_credit_limit
        user["credits_available"] = min(credit_limit, user["credits_available"] + 1)
        if user["credits_available"] >= credit_limit:
            user["recovery_started_at"] = None
        save_user_quota(connection, user, now)


def format_quota(user: dict, now: datetime) -> dict:
    unlimited = user["role"] == "ADMIN"
    trial_credits = int(user.get("trial_credits") or 0)
    paid_credits = int(user.get("paid_credits") or 0)
    return {
        "credits": None if unlimited else (trial_credits + paid_credits),
        "unlimited": unlimited,
        "recovery_seconds": None,
        "trial_credits": trial_credits,
        "paid_credits": paid_credits,
        "email_verified": user.get("email_verified_at") is not None,
    }


def get_quota(user_id) -> dict:
    with database.connect(bounded=True) as connection:
        user = connection.execute("SELECT * FROM users WHERE id=%s FOR NO KEY UPDATE", (user_id,)).fetchone()
        if user is None:
            raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")
        return format_quota(user, utcnow())
