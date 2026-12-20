"""Configurable user credit quota management (spend, refund, time-based recovery)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math

from app.core import database
from app.core.config import get_settings
from app.core.errors import NotFoundError


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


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
    window = timedelta(seconds=get_settings().user_credit_recovery_seconds)
    seconds = (
        None
        if unlimited or user["recovery_started_at"] is None
        else max(0, math.ceil((user["recovery_started_at"] + window - now).total_seconds()))
    )
    return {
        "credits": None if unlimited else user["credits_available"],
        "unlimited": unlimited,
        "recovery_seconds": seconds,
    }


def get_quota(user_id) -> dict:
    with database.connect(bounded=True) as connection:
        user = connection.execute("SELECT * FROM users WHERE id=%s FOR NO KEY UPDATE", (user_id,)).fetchone()
        if user is None:
            raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")
        now = utcnow()
        recover_credits(connection, user, now)
        return format_quota(user, now)
