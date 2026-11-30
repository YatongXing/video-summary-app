"""PostgreSQL advisory-lock rate limiting helpers shared across auth and admin search."""

from datetime import datetime, timedelta, timezone
import hashlib
import math


def subject_digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def acquire_limit_locks(connection, keys) -> None:
    """Acquire sorted transaction advisory locks and ensure limit rows exist."""
    for scope, subject, _ in sorted(keys):
        lock = int.from_bytes(hashlib.sha256((scope + subject).encode()).digest()[:8], "big", signed=True)
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (lock,))
        connection.execute(
            "INSERT INTO auth_limits(scope,subject_hash) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (scope, subject),
        )


def check_sliding_block_limits(connection, keys, *, window_seconds: int) -> bool:
    """Return True if all keys are currently unblocked, resetting expired windows."""
    acquire_limit_locks(connection, keys)
    now = datetime.now(timezone.utc)
    window = timedelta(seconds=window_seconds)
    for scope, subject, _ in keys:
        row = connection.execute(
            "SELECT * FROM auth_limits WHERE scope=%s AND subject_hash=%s FOR UPDATE",
            (scope, subject),
        ).fetchone()
        if row["blocked_until"] and row["blocked_until"] > now:
            return False
        if row["window_started_at"] + window <= now or row["blocked_until"]:
            connection.execute(
                "UPDATE auth_limits SET window_started_at=%s,failure_count=0,blocked_until=NULL WHERE scope=%s AND subject_hash=%s",
                (now, scope, subject),
            )
    return True


def record_sliding_failure(connection, keys, *, block_seconds: int) -> None:
    for scope, subject, limit in keys:
        connection.execute(
            """UPDATE auth_limits SET failure_count=failure_count+1,
            blocked_until=CASE WHEN failure_count+1>=%s THEN now()+(%s * interval '1 second') ELSE NULL END
            WHERE scope=%s AND subject_hash=%s""",
            (limit, block_seconds, scope, subject),
        )


def enforce_fixed_window_rate(connection, keys, *, window_seconds: int = 60) -> int:
    """Increment fixed-window buckets; return 0 if allowed or positive wait seconds if exceeded."""
    acquire_limit_locks(connection, keys)
    wait = 0
    window = timedelta(seconds=window_seconds)
    for scope, subject, maximum in sorted(keys):
        row = connection.execute(
            "SELECT *,clock_timestamp() AS at FROM auth_limits WHERE scope=%s AND subject_hash=%s FOR UPDATE",
            (scope, subject),
        ).fetchone()
        if row["window_started_at"] + window <= row["at"]:
            connection.execute(
                "UPDATE auth_limits SET failure_count=1,window_started_at=clock_timestamp(),blocked_until=NULL WHERE scope=%s AND subject_hash=%s",
                (scope, subject),
            )
        elif row["failure_count"] >= maximum:
            wait = max(wait, math.ceil((row["window_started_at"] + window - row["at"]).total_seconds()))
        else:
            connection.execute(
                "UPDATE auth_limits SET failure_count=failure_count+1 WHERE scope=%s AND subject_hash=%s",
                (scope, subject),
            )
    return wait
