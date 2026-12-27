"""Redemption codes, account credit balances/ledger, and admin credit grants."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
from uuid import UUID, uuid4

from fastapi import Request
from psycopg.types.json import Jsonb

from app.core import database, security
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, NotFoundError, RateLimitError

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_CLEAN_RE = re.compile(r"[\s-]+")
_CODE_VALID_RE = re.compile(r"^[A-Z0-9]{8,32}$")


def normalize_code(raw: str) -> str:
    return _CODE_CLEAN_RE.sub("", (raw or "").strip().upper())


def hash_code(normalized: str) -> str:
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def generate_raw_code() -> tuple[str, str]:
    chars = "".join(secrets.choice(_ALPHABET) for _ in range(12))
    raw = f"VSA-{chars[0:4]}-{chars[4:8]}-{chars[8:12]}"
    prefix = f"VSA-{chars[0:4]}"
    return raw, prefix


def _validate_pagination(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100 or not 0 <= offset <= 10000:
        raise AppError("INVALID_PAGINATION", "分页参数无效。", status=422)


def _iso_or_none(value) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _serialize_code_row(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "code_prefix": row["code_prefix"],
        "credits": int(row["credits"]),
        "max_uses": int(row["max_uses"]),
        "used_count": int(row["used_count"]),
        "expires_at": _iso_or_none(row.get("expires_at")),
        "disabled_at": _iso_or_none(row.get("disabled_at")),
        "note": row.get("note") or "",
        "created_by_user_id": str(row["created_by_user_id"]) if row.get("created_by_user_id") else None,
        "created_at": _iso_or_none(row.get("created_at")),
    }


def _fail_redeem(connection, keys, *, block_seconds: int, code: str, detail: str, status: int) -> None:
    security.record_sliding_failure(connection, keys, block_seconds=block_seconds)
    connection.commit()
    raise AppError(code, detail, status=status)


def generate_codes(
    *,
    count: int = 1,
    credits: int,
    max_uses: int = 1,
    expires_in_days: int | None = None,
    note: str = "",
    created_by_user_id=None,
) -> list[dict]:
    if not 1 <= count <= 100:
        raise AppError("INVALID_REQUEST", "生成数量需在 1 到 100 之间。", status=422)
    if not 1 <= credits <= 100000:
        raise AppError("INVALID_REQUEST", "积分数需在 1 到 100000 之间。", status=422)
    if not 1 <= max_uses <= 100000:
        raise AppError("INVALID_REQUEST", "最大使用次数需在 1 到 100000 之间。", status=422)
    if expires_in_days is not None and not 1 <= expires_in_days <= 3650:
        raise AppError("INVALID_REQUEST", "有效天数需在 1 到 3650 之间。", status=422)
    cleaned_note = (note or "").strip()[:200]
    expires_at = (
        datetime.now(timezone.utc) + timedelta(days=expires_in_days)
        if expires_in_days is not None
        else None
    )

    created: list[dict] = []
    with database.connect(bounded=True) as connection:
        for _ in range(count):
            inserted = None
            raw_code = ""
            for _attempt in range(10):
                raw_code, prefix = generate_raw_code()
                code_hash = hash_code(normalize_code(raw_code))
                inserted = connection.execute(
                    """INSERT INTO redemption_codes (
                           code_hash, code_prefix, credits, max_uses, expires_at, note, created_by_user_id
                       ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                       ON CONFLICT (code_hash) DO NOTHING
                       RETURNING id, code_prefix, credits, max_uses, used_count,
                                 expires_at, disabled_at, note, created_by_user_id, created_at""",
                    (code_hash, prefix, credits, max_uses, expires_at, cleaned_note, created_by_user_id),
                ).fetchone()
                if inserted is not None:
                    break
            if inserted is None:
                raise ConflictError("CODE_GENERATION_FAILED", "生成兑换码失败，请重试。")
            item = _serialize_code_row(inserted)
            item["code"] = raw_code
            created.append(item)
    return created


def list_codes(*, limit: int = 50, offset: int = 0) -> dict:
    _validate_pagination(limit, offset)
    with database.connect(bounded=True) as connection:
        total = int(connection.execute("SELECT count(*) AS n FROM redemption_codes").fetchone()["n"])
        rows = connection.execute(
            """SELECT id, code_prefix, credits, max_uses, used_count,
                      expires_at, disabled_at, note, created_by_user_id, created_at
               FROM redemption_codes
               ORDER BY created_at DESC, id DESC
               LIMIT %s OFFSET %s""",
            (limit, offset),
        ).fetchall()
    return {
        "codes": [_serialize_code_row(row) for row in rows],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def disable_code(code_id: UUID) -> dict:
    with database.connect(bounded=True) as connection:
        row = connection.execute(
            """UPDATE redemption_codes
               SET disabled_at = COALESCE(disabled_at, now())
               WHERE id = %s
               RETURNING id, code_prefix, credits, max_uses, used_count,
                         expires_at, disabled_at, note, created_by_user_id, created_at""",
            (code_id,),
        ).fetchone()
    if row is None:
        raise NotFoundError("CODE_NOT_FOUND", "兑换码不存在。")
    return _serialize_code_row(row)


def redeem_code(request: Request, user, raw_code: str) -> dict:
    """Atomically redeem a code under global lock order: auth_limits -> users -> redemption_codes."""
    settings = get_settings()
    source = security.client_ip(request)
    keys = [
        ("redeem_actor", security.subject_digest(str(user.id)), settings.auth_account_limit),
        ("redeem_source", security.subject_digest(source), settings.auth_source_limit),
    ]
    with database.connect(bounded=True) as connection:
        if not security.check_sliding_block_limits(connection, keys, window_seconds=settings.auth_window_seconds):
            raise RateLimitError("RATE_LIMITED", "请求过于频繁，请稍后重试。")

        user_row = connection.execute(
            "SELECT id, email_normalized, trial_credits, paid_credits FROM users WHERE id = %s AND disabled_at IS NULL FOR UPDATE",
            (user.id,),
        ).fetchone()
        if user_row is None:
            raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")

        normalized = normalize_code(raw_code)
        if not _CODE_VALID_RE.fullmatch(normalized):
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="INVALID_CODE",
                detail="兑换码格式无效或不存在。",
                status=400,
            )

        digest = hash_code(normalized)
        code_row = connection.execute(
            "SELECT * FROM redemption_codes WHERE code_hash = %s FOR UPDATE",
            (digest,),
        ).fetchone()
        if code_row is None:
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="INVALID_CODE",
                detail="兑换码无效或不存在。",
                status=400,
            )
        if code_row["disabled_at"] is not None:
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="CODE_DISABLED",
                detail="兑换码已停用。",
                status=400,
            )
        now = datetime.now(timezone.utc)
        if code_row["expires_at"] is not None and code_row["expires_at"] <= now:
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="CODE_EXPIRED",
                detail="兑换码已过期。",
                status=400,
            )
        if int(code_row["used_count"]) >= int(code_row["max_uses"]):
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="CODE_EXHAUSTED",
                detail="兑换码已被领完。",
                status=409,
            )

        existing_claim = connection.execute(
            "SELECT 1 FROM redemption_claims WHERE code_id = %s AND user_id = %s",
            (code_row["id"], user.id),
        ).fetchone()
        if existing_claim is not None:
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="CODE_ALREADY_CLAIMED",
                detail="您已使用过该兑换码。",
                status=409,
            )

        email_digest = security.subject_digest(user_row["email_normalized"])
        credits = int(code_row["credits"])
        conflict_claim = False
        with connection.transaction():
            email_claimed = connection.execute(
                """INSERT INTO redemption_claim_emails (code_id, email_digest)
                   VALUES (%s, %s)
                   ON CONFLICT (code_id, email_digest) DO NOTHING
                   RETURNING email_digest""",
                (code_row["id"], email_digest),
            ).fetchone()
            if email_claimed is None:
                conflict_claim = True
            else:
                claim = connection.execute(
                    """INSERT INTO redemption_claims (code_id, user_id, credits_granted)
                       VALUES (%s, %s, %s)
                       ON CONFLICT (code_id, user_id) DO NOTHING
                       RETURNING id""",
                    (code_row["id"], user.id, credits),
                ).fetchone()
                if claim is None:
                    conflict_claim = True
                    # Undo email digest insert cleanly via explicit delete (matches fake DBs and Postgres).
                    connection.execute(
                        "DELETE FROM redemption_claim_emails WHERE code_id = %s AND email_digest = %s",
                        (code_row["id"], email_digest),
                    )
        if conflict_claim:
            _fail_redeem(
                connection,
                keys,
                block_seconds=settings.auth_block_seconds,
                code="CODE_ALREADY_CLAIMED",
                detail="您已使用过该兑换码。",
                status=409,
            )

        connection.execute(
            "UPDATE redemption_codes SET used_count = used_count + 1 WHERE id = %s",
            (code_row["id"],),
        )
        updated_user = connection.execute(
            """UPDATE users
               SET paid_credits = paid_credits + %s, updated_at = now()
               WHERE id = %s
               RETURNING trial_credits, paid_credits""",
            (credits, user.id),
        ).fetchone()
        connection.execute(
            """INSERT INTO credit_ledger (user_id, event_key, event_type, delta, bucket, meta)
               VALUES (%s, %s, 'REDEEM', %s, 'PAID', %s)""",
            (
                user.id,
                f"redeem:{code_row['id']}:{user.id}",
                credits,
                Jsonb({"code_prefix": code_row["code_prefix"]}),
            ),
        )
        connection.execute(
            "DELETE FROM auth_limits WHERE scope = %s AND subject_hash = %s",
            ("redeem_actor", security.subject_digest(str(user.id))),
        )

    return {
        "credits_granted": credits,
        "trial_credits": int(updated_user["trial_credits"]),
        "paid_credits": int(updated_user["paid_credits"]),
        "code_prefix": code_row["code_prefix"],
    }


def get_account_credits(user_id, *, limit: int = 20, offset: int = 0) -> dict:
    _validate_pagination(limit, offset)
    settings = get_settings()
    with database.connect(bounded=True) as connection:
        user_row = connection.execute(
            "SELECT trial_credits, paid_credits, email_verified_at FROM users WHERE id = %s",
            (user_id,),
        ).fetchone()
        if user_row is None:
            raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")
        total = int(
            connection.execute(
                "SELECT count(*) AS n FROM credit_ledger WHERE user_id = %s",
                (user_id,),
            ).fetchone()["n"]
        )
        rows = connection.execute(
            """SELECT id, task_id, event_type, delta, bucket, meta, created_at
               FROM credit_ledger
               WHERE user_id = %s
               ORDER BY created_at DESC, id DESC
               LIMIT %s OFFSET %s""",
            (user_id, limit, offset),
        ).fetchall()

    return {
        "trial_credits": int(user_row["trial_credits"]),
        "paid_credits": int(user_row["paid_credits"]),
        "email_verified": user_row["email_verified_at"] is not None,
        "trial_max_duration_seconds": settings.trial_max_duration_seconds,
        "ledger": [
            {
                "id": str(r["id"]),
                "task_id": str(r["task_id"]) if r.get("task_id") else None,
                "event_type": r["event_type"],
                "delta": int(r["delta"]),
                "bucket": r["bucket"],
                "meta": dict(r["meta"]) if isinstance(r.get("meta"), dict) else {},
                "created_at": _iso_or_none(r.get("created_at")),
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def admin_list_users(*, query: str = "", limit: int = 50, offset: int = 0) -> dict:
    _validate_pagination(limit, offset)
    needle = (query or "").strip().lower()
    with database.connect(bounded=True) as connection:
        if needle:
            total = int(
                connection.execute(
                    """SELECT count(*) AS n FROM users
                       WHERE strpos(lower(email_normalized), %s) > 0
                          OR strpos(lower(username), %s) > 0""",
                    (needle, needle),
                ).fetchone()["n"]
            )
            rows = connection.execute(
                """SELECT id, email_normalized, username, role, email_verified_at,
                          trial_credits, paid_credits, disabled_at, created_at
                   FROM users
                   WHERE strpos(lower(email_normalized), %s) > 0
                      OR strpos(lower(username), %s) > 0
                   ORDER BY created_at DESC, id DESC
                   LIMIT %s OFFSET %s""",
                (needle, needle, limit, offset),
            ).fetchall()
        else:
            total = int(connection.execute("SELECT count(*) AS n FROM users").fetchone()["n"])
            rows = connection.execute(
                """SELECT id, email_normalized, username, role, email_verified_at,
                          trial_credits, paid_credits, disabled_at, created_at
                   FROM users
                   ORDER BY created_at DESC, id DESC
                   LIMIT %s OFFSET %s""",
                (limit, offset),
            ).fetchall()

    return {
        "users": [
            {
                "id": str(r["id"]),
                "email": r["email_normalized"],
                "username": r["username"],
                "role": r["role"],
                "email_verified": r["email_verified_at"] is not None,
                "trial_credits": int(r["trial_credits"]),
                "paid_credits": int(r["paid_credits"]),
                "disabled_at": _iso_or_none(r.get("disabled_at")),
                "created_at": _iso_or_none(r.get("created_at")),
            }
            for r in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def admin_grant_credits(
    *,
    user_id,
    bucket: str = "PAID",
    delta: int,
    note: str = "",
    actor_id=None,
    idempotency_key: str | None = None,
) -> dict:
    norm_bucket = (bucket or "").strip().upper()
    if norm_bucket not in ("PAID", "TRIAL"):
        raise AppError("INVALID_REQUEST", "积分桶必须为 PAID 或 TRIAL。", status=422)
    if not isinstance(delta, int) or delta == 0 or not -100000 <= delta <= 100000:
        raise AppError("INVALID_REQUEST", "积分变动值需在 -100000 到 100000 之间且不为 0。", status=422)
    cleaned_note = (note or "").strip()[:200]
    raw_key = (idempotency_key or "").strip()
    event_key = f"admin_grant:{raw_key[:120]}" if raw_key else f"admin_grant:{uuid4()}"
    col = "paid_credits" if norm_bucket == "PAID" else "trial_credits"

    with database.connect(bounded=True) as connection:
        user_row = connection.execute(
            "SELECT id, email_normalized, trial_credits, paid_credits FROM users WHERE id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        if user_row is None:
            raise NotFoundError("ACCOUNT_NOT_FOUND", "账户不存在。")

        meta = {"note": cleaned_note}
        if actor_id is not None:
            meta["actor_id"] = str(actor_id)
        inserted = connection.execute(
            """INSERT INTO credit_ledger (user_id, event_key, event_type, delta, bucket, meta)
               VALUES (%s, %s, 'ADMIN_GRANT', %s, %s, %s)
               ON CONFLICT (event_key) DO NOTHING
               RETURNING id""",
            (user_id, event_key, delta, norm_bucket, Jsonb(meta)),
        ).fetchone()
        if inserted is None:
            existing = connection.execute(
                "SELECT user_id, bucket, delta FROM credit_ledger WHERE event_key = %s",
                (event_key,),
            ).fetchone()
            if (
                existing is None
                or str(existing["user_id"]) != str(user_id)
                or existing["bucket"] != norm_bucket
                or int(existing["delta"]) != delta
            ):
                raise ConflictError("IDEMPOTENCY_KEY_CONFLICT", "幂等键已用于其他账户或不同参数的积分操作。")
            return {
                "user_id": str(user_row["id"]),
                "email": user_row["email_normalized"],
                "bucket": existing["bucket"],
                "delta": int(existing["delta"]),
                "trial_credits": int(user_row["trial_credits"]),
                "paid_credits": int(user_row["paid_credits"]),
                "event_key": event_key,
                "applied": False,
            }

        if int(user_row[col]) + delta < 0:
            raise ConflictError("INSUFFICIENT_CREDITS", "扣减后余额不能为负数。")

        updated = connection.execute(
            f"""UPDATE users
                SET {col} = {col} + %s, updated_at = now()
                WHERE id = %s
                RETURNING id, email_normalized, trial_credits, paid_credits""",
            (delta, user_id),
        ).fetchone()

    return {
        "user_id": str(updated["id"]),
        "email": updated["email_normalized"],
        "bucket": norm_bucket,
        "delta": delta,
        "trial_credits": int(updated["trial_credits"]),
        "paid_credits": int(updated["paid_credits"]),
        "event_key": event_key,
        "applied": True,
    }
