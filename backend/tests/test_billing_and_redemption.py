"""Unit tests for M3 hybrid credit billing, atomic refunds, redemption codes, admin API, and CLI."""

from __future__ import annotations

from contextlib import contextmanager
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app import cli
from app.core import config, errors, security
from app.main import create_app
from app.services import (
    auth_service,
    cleanup_service,
    ingest_service,
    quota_service,
    redemption_service,
    task_service,
)
from app.sources.base import AUDIO_ONLY, FetchedSource, SourceError
from app.worker import pipeline as worker_pipeline
from app.worker import queue as task_queue


def _make_request(host: str = "127.0.0.1"):
    return SimpleNamespace(client=SimpleNamespace(host=host), headers={}, cookies={})


class _Cur:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows if rows is not None else ([] if row is None else [row])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


class _FakeBillingDB:
    def __init__(self):
        self.users: dict = {}
        self.providers: dict = {}
        self.tasks: dict = {}
        self.attempts: list[dict] = []
        self.assets: list[dict] = []
        self.ledger: dict[str, dict] = {}
        self.quota_events: list[dict] = []
        self.codes: dict = {}
        self.claims: set[tuple] = set()
        self.claim_emails: set[tuple] = set()
        self.limits: dict[tuple[str, str], dict] = {}
        self.commits = 0

    def add_user(
        self,
        email: str = "u@example.com",
        *,
        role: str = "USER",
        verified: bool = True,
        trial_credits: int = 0,
        paid_credits: int = 0,
        credits_available: int = 0,
    ):
        uid = uuid4()
        now = datetime.now(timezone.utc)
        row = {
            "id": uid,
            "email_normalized": email,
            "username": email.split("@", 1)[0],
            "role": role,
            "email_verified_at": now if verified else None,
            "trial_credits": trial_credits,
            "paid_credits": paid_credits,
            "credits_available": credits_available,
            "recovery_started_at": None,
            "disabled_at": None,
            "created_at": now,
        }
        self.users[uid] = row
        return row

    def add_provider(self, *, scope: str = "global", category: str = "video"):
        pid = uuid4()
        self.providers[pid] = {"id": pid, "scope": scope, "category": category}
        return pid

    def add_task(
        self,
        user_id,
        *,
        status: str = "QUEUED",
        billing_bucket: str = "NONE",
        billing_amount: int = 0,
        retry_count: int = 0,
        duration_seconds: float | None = 120.0,
        model_provider_id=None,
        asr_provider_id=None,
        deletion_requested_at=None,
        lease_expires_at=None,
        lease_generation: int = 0,
    ):
        tid = uuid4()
        now = datetime.now(timezone.utc)
        row = {
            "id": tid,
            "user_id": user_id,
            "source_type": "LOCAL",
            "source_platform": None,
            "source_url": None,
            "source_meta": None,
            "combine_visual": False,
            "display_filename": "clip.mp4",
            "duration_seconds": duration_seconds,
            "requested_model": "gpt-test",
            "requested_model_provider_id": model_provider_id,
            "requested_asr_model": None,
            "requested_asr_provider_id": asr_provider_id,
            "evidence_mode": "AUDIO_ONLY",
            "output_language": "zh",
            "note_style": "detailed",
            "extra_prompt": "",
            "status": status,
            "stage": "QUEUED" if status == "QUEUED" else "PREPARING",
            "transcript": None,
            "subtitles": None,
            "visual_facts_cache": None,
            "failure_category": None,
            "failure_code": None,
            "retry_count": retry_count,
            "cooldown_until": None,
            "lease_generation": lease_generation,
            "lease_owner": "w1" if status == "PROCESSING" else None,
            "lease_expires_at": lease_expires_at,
            "last_heartbeat_at": None,
            "created_at": now,
            "submitted_at": now,
            "started_at": now if status == "PROCESSING" else None,
            "finished_at": None,
            "deletion_requested_at": deletion_requested_at,
            "deleted_at": None,
            "billing_bucket": billing_bucket,
            "billing_amount": billing_amount,
        }
        self.tasks[tid] = row
        return row

    def connect(self, bounded: bool = True):
        db = self

        class _Tx:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        class _Conn:
            def transaction(self):
                return _Tx()

            def commit(self):
                db.commits += 1

            def execute(self, sql: str, params=()):
                s = " ".join(sql.split())
                if "pg_advisory_xact_lock" in s:
                    return _Cur()
                # auth_limits
                if s.startswith("INSERT INTO auth_limits"):
                    db.limits.setdefault(
                        (params[0], params[1]),
                        {
                            "scope": params[0],
                            "subject_hash": params[1],
                            "window_started_at": datetime.now(timezone.utc),
                            "failure_count": 0,
                            "blocked_until": None,
                        },
                    )
                    return _Cur()
                if s.startswith("SELECT * FROM auth_limits"):
                    return _Cur(row=dict(db.limits[(params[0], params[1])]))
                if s.startswith("UPDATE auth_limits SET window_started_at="):
                    now_val, scope, subject = params
                    entry = db.limits[(scope, subject)]
                    entry["window_started_at"] = now_val
                    entry["failure_count"] = 0
                    entry["blocked_until"] = None
                    return _Cur()
                if s.startswith("UPDATE auth_limits SET failure_count = failure_count + 1"):
                    limit, block_seconds, scope, subject = params
                    entry = db.limits[(scope, subject)]
                    entry["failure_count"] += 1
                    if entry["failure_count"] >= limit:
                        entry["blocked_until"] = datetime.now(timezone.utc) + timedelta(seconds=block_seconds)
                    return _Cur()
                if s.startswith("DELETE FROM auth_limits WHERE scope = %s"):
                    db.limits.pop((params[0], params[1]), None)
                    return _Cur()

                # model_providers
                if s.startswith("SELECT 1 FROM model_providers WHERE id = ANY(%s::uuid[]) AND scope = 'global'"):
                    ids = set(str(i) for i in params[0])
                    assert all(hasattr(i, "hex") for i in params[0]), "provider IDs must be UUID objects"
                    found = any(str(pid) in ids and p["scope"] == "global" for pid, p in db.providers.items())
                    return _Cur(row={"?column?": 1} if found else None)

                # users
                if s.startswith("SELECT id, paid_credits FROM users WHERE id = %s FOR UPDATE"):
                    row = db.users.get(params[0])
                    return _Cur(row={"id": row["id"], "paid_credits": row["paid_credits"]} if row else None)
                if "FROM task_attempts ta" in s:
                    return _Cur(row={"n": 0})
                if s.startswith("SELECT id, role, email_verified_at, trial_credits, paid_credits FROM users WHERE id = %s"):
                    row = db.users.get(params[0])
                    return _Cur(row=dict(row) if row else None)
                if s.startswith("SELECT id, trial_credits, paid_credits FROM users WHERE id = %s AND disabled_at IS NULL"):
                    row = db.users.get(params[0])
                    return _Cur(row=dict(row) if row and row["disabled_at"] is None else None)
                if s.startswith("SELECT trial_credits, paid_credits, email_verified_at FROM users WHERE id = %s"):
                    row = db.users.get(params[0])
                    return _Cur(row=dict(row) if row else None)
                if s.startswith("SELECT id, email_normalized, trial_credits, paid_credits FROM users WHERE id = %s"):
                    row = db.users.get(params[0])
                    return _Cur(row=dict(row) if row else None)
                if s.startswith("SELECT id, role, paid_credits FROM users WHERE id = %s FOR UPDATE"):
                    row = db.users.get(params[0])
                    return _Cur(row={"id": row["id"], "role": row["role"], "paid_credits": row["paid_credits"]} if row else None)
                if s.startswith("SELECT id, email_normalized FROM users WHERE email_normalized = %s"):
                    for u in db.users.values():
                        if u["email_normalized"] == params[0]:
                            return _Cur(row=dict(u))
                    return _Cur(row=None)
                if s.startswith("SELECT id FROM users WHERE id = %s FOR UPDATE"):
                    row = db.users.get(params[0])
                    return _Cur(row={"id": row["id"]} if row else None)
                if s.startswith("SELECT * FROM users WHERE id=%s"):
                    row = db.users.get(params[0])
                    return _Cur(row=dict(row) if row else None)
                if s.startswith("UPDATE users SET trial_credits = trial_credits - 1"):
                    db.users[params[0]]["trial_credits"] -= 1
                    return _Cur()
                if s.startswith("UPDATE users SET paid_credits = paid_credits - 1"):
                    db.users[params[0]]["paid_credits"] -= 1
                    return _Cur()
                if s.startswith("UPDATE users SET trial_credits = trial_credits + 1, updated_at = now() WHERE id = %s"):
                    db.users[params[0]]["trial_credits"] += 1
                    return _Cur(row=dict(db.users[params[0]]))
                if s.startswith("UPDATE users SET trial_credits = trial_credits + %s"):
                    delta, uid = params
                    db.users[uid]["trial_credits"] += delta
                    return _Cur(row=dict(db.users[uid]))
                if s.startswith("UPDATE users SET paid_credits = paid_credits + %s"):
                    delta, uid = params
                    db.users[uid]["paid_credits"] += delta
                    return _Cur(row=dict(db.users[uid]))

                # credit_ledger
                if s.startswith("SELECT 1 FROM credit_ledger WHERE event_key = %s"):
                    return _Cur(row={"?column?": 1} if params[0] in db.ledger else None)
                if s.startswith("SELECT user_id, bucket, delta FROM credit_ledger WHERE event_key = %s"):
                    row = db.ledger.get(params[0])
                    return _Cur(
                        row={
                            "user_id": row["user_id"],
                            "bucket": row["bucket"],
                            "delta": row["delta"],
                        }
                        if row
                        else None
                    )
                if s.startswith("SELECT id, user_id, bucket, delta FROM credit_ledger WHERE event_key = %s"):
                    row = db.ledger.get(params[0])
                    return _Cur(
                        row={
                            "id": row["id"],
                            "user_id": row["user_id"],
                            "bucket": row["bucket"],
                            "delta": row["delta"],
                        }
                        if row
                        else None
                    )
                if s.startswith("SELECT count(*) AS n FROM credit_ledger WHERE user_id = %s"):
                    n = sum(1 for e in db.ledger.values() if e["user_id"] == params[0])
                    return _Cur(row={"n": n})
                if s.startswith("SELECT id, task_id, event_type, delta, bucket, meta, created_at FROM credit_ledger"):
                    uid, limit, offset = params
                    items = [dict(e) for e in db.ledger.values() if e["user_id"] == uid]
                    items.sort(key=lambda e: e["created_at"], reverse=True)
                    return _Cur(rows=items[offset : offset + limit])
                if s.startswith("SELECT task_id, event_key FROM credit_ledger WHERE task_id = ANY(%s)"):
                    tids = set(params[0])
                    return _Cur(rows=[{"task_id": e["task_id"], "event_key": e["event_key"]} for e in db.ledger.values() if e.get("task_id") in tids])
                if s.startswith("INSERT INTO credit_ledger (user_id, task_id, event_key, event_type, delta, bucket, meta)"):
                    if "'SPEND_PAID', -1, 'PAID'" in s:
                        uid, tid, event_key, meta = params
                        event_type, delta, bucket = "SPEND_PAID", -1, "PAID"
                    elif "'REFUND_TRIAL', 1, 'TRIAL'" in s:
                        uid, tid, event_key, meta = params
                        event_type, delta, bucket = "REFUND_TRIAL", 1, "TRIAL"
                    else:
                        uid, tid, event_key, event_type, delta_or_bucket, *rest = params
                        if "VALUES (%s, %s, %s, %s, -1," in s:
                            bucket, meta = delta_or_bucket, rest[0]
                            delta = -1
                        else:
                            delta, bucket, meta = delta_or_bucket, rest[0], rest[1]
                    if event_key in db.ledger:
                        return _Cur(row=None)
                    entry = {
                        "id": uuid4(),
                        "user_id": uid,
                        "task_id": tid,
                        "event_key": event_key,
                        "event_type": event_type,
                        "delta": delta,
                        "bucket": bucket,
                        "meta": meta.obj if hasattr(meta, "obj") else meta,
                        "created_at": datetime.now(timezone.utc),
                    }
                    db.ledger[event_key] = entry
                    return _Cur(row={"id": entry["id"]})
                if s.startswith("INSERT INTO credit_ledger (user_id, event_key, event_type, delta, bucket, meta)"):
                    if "'REDEEM'" in s:
                        uid, event_key, delta, meta = params
                        event_type, bucket = "REDEEM", "PAID"
                    else:
                        uid, event_key, delta, bucket, meta = params
                        event_type = "ADMIN_GRANT"
                    if event_key in db.ledger:
                        return _Cur(row=None)
                    entry = {
                        "id": uuid4(),
                        "user_id": uid,
                        "task_id": None,
                        "event_key": event_key,
                        "event_type": event_type,
                        "delta": delta,
                        "bucket": bucket,
                        "meta": meta.obj if hasattr(meta, "obj") else meta,
                        "created_at": datetime.now(timezone.utc),
                    }
                    db.ledger[event_key] = entry
                    return _Cur(row={"id": entry["id"]})

                # redemption_codes & claims
                if s.startswith("INSERT INTO redemption_codes"):
                    code_hash, prefix, credits, max_uses, expires_at, note, creator = params
                    if any(c["code_hash"] == code_hash for c in db.codes.values()):
                        return _Cur(row=None)
                    cid = uuid4()
                    row = {
                        "id": cid,
                        "code_hash": code_hash,
                        "code_prefix": prefix,
                        "credits": credits,
                        "max_uses": max_uses,
                        "used_count": 0,
                        "expires_at": expires_at,
                        "disabled_at": None,
                        "note": note,
                        "created_by_user_id": creator,
                        "created_at": datetime.now(timezone.utc),
                    }
                    db.codes[cid] = row
                    return _Cur(row=dict(row))
                if s.startswith("SELECT count(*) AS n FROM redemption_codes"):
                    return _Cur(row={"n": len(db.codes)})
                if s.startswith("SELECT id, code_prefix, credits, max_uses, used_count"):
                    limit, offset = params
                    items = sorted(db.codes.values(), key=lambda c: c["created_at"], reverse=True)
                    return _Cur(rows=[dict(c) for c in items[offset : offset + limit]])
                if s.startswith("UPDATE redemption_codes SET disabled_at"):
                    row = db.codes.get(params[0])
                    if not row:
                        return _Cur(row=None)
                    if row["disabled_at"] is None:
                        row["disabled_at"] = datetime.now(timezone.utc)
                    return _Cur(row=dict(row))
                if s.startswith("SELECT * FROM redemption_codes WHERE code_hash = %s"):
                    for c in db.codes.values():
                        if c["code_hash"] == params[0]:
                            return _Cur(row=dict(c))
                    return _Cur(row=None)
                if s.startswith("SELECT 1 FROM redemption_claims WHERE code_id = %s AND user_id = %s"):
                    return _Cur(row={"?column?": 1} if (params[0], params[1]) in db.claims else None)
                if s.startswith("DELETE FROM redemption_claim_emails WHERE code_id = %s AND email_digest = %s"):
                    db.claim_emails.discard((params[0], params[1]))
                    return _Cur()
                if s.startswith("INSERT INTO redemption_claim_emails"):
                    code_id, digest = params
                    if (code_id, digest) in db.claim_emails:
                        return _Cur(row=None)
                    db.claim_emails.add((code_id, digest))
                    return _Cur(row={"email_digest": digest})
                if s.startswith("INSERT INTO redemption_claims"):
                    code_id, uid, _credits = params
                    if (code_id, uid) in db.claims:
                        return _Cur(row=None)
                    db.claims.add((code_id, uid))
                    return _Cur(row={"id": uuid4()})
                if s.startswith("UPDATE redemption_codes SET used_count = used_count + 1"):
                    db.codes[params[0]]["used_count"] += 1
                    return _Cur()

                # tasks
                if s.startswith("INSERT INTO tasks"):
                    tid = uuid4()
                    now = datetime.now(timezone.utc)
                    if "'LOCAL'" in s:
                        (uid, comb, fname, dur, model, mpid, asr_m, asr_pid, ev, lang, style, extra) = params
                        stype, plat, url, meta = "LOCAL", None, None, None
                    else:
                        (uid, plat, url, meta, comb, fname, model, mpid, asr_m, asr_pid, ev, lang, style, extra) = params
                        stype, dur = "URL", None
                    row = {
                        "id": tid,
                        "user_id": uid,
                        "source_type": stype,
                        "source_platform": plat,
                        "source_url": url,
                        "source_meta": meta,
                        "combine_visual": comb,
                        "display_filename": fname,
                        "duration_seconds": dur,
                        "requested_model": model,
                        "requested_model_provider_id": mpid,
                        "requested_asr_model": asr_m,
                        "requested_asr_provider_id": asr_pid,
                        "evidence_mode": ev,
                        "output_language": lang,
                        "note_style": style,
                        "extra_prompt": extra,
                        "status": "QUEUED",
                        "stage": "QUEUED",
                        "failure_category": None,
                        "failure_code": None,
                        "retry_count": 0,
                        "cooldown_until": None,
                        "lease_generation": 0,
                        "lease_owner": None,
                        "lease_expires_at": None,
                        "created_at": now,
                        "submitted_at": now,
                        "started_at": None,
                        "finished_at": None,
                        "deletion_requested_at": None,
                        "deleted_at": None,
                        "billing_bucket": "NONE",
                        "billing_amount": 0,
                    }
                    db.tasks[tid] = row
                    return _Cur(row=dict(row))
                if s.startswith("UPDATE tasks SET billing_bucket=%s, billing_amount=%s WHERE id=%s"):
                    bucket, amount, tid = params
                    db.tasks[tid]["billing_bucket"] = bucket
                    db.tasks[tid]["billing_amount"] = amount
                    return _Cur()
                if s.startswith("UPDATE tasks SET billing_bucket = 'PAID', billing_amount = 1 WHERE id = %s"):
                    tid = params[0]
                    db.tasks[tid]["billing_bucket"] = "PAID"
                    db.tasks[tid]["billing_amount"] = 1
                    return _Cur()
                if s.startswith("SELECT count(*) AS n FROM tasks WHERE user_id = %s AND status = 'QUEUED'"):
                    uid = params[0]
                    n = sum(
                        1 for t in db.tasks.values()
                        if t["user_id"] == uid
                        and t["status"] == "QUEUED"
                        and t.get("deletion_requested_at") is None
                        and t.get("deleted_at") is None
                    )
                    return _Cur(row={"n": n})
                if s.startswith("SELECT user_id FROM tasks WHERE id=%s"):
                    t = db.tasks.get(params[0])
                    return _Cur(row={"user_id": t["user_id"]} if t else None)
                if s.startswith("SELECT * FROM tasks WHERE id=%s AND user_id=%s FOR UPDATE"):
                    t = db.tasks.get(params[0])
                    if t and t["user_id"] == params[1]:
                        return _Cur(row=dict(t))
                    return _Cur(row=None)
                if s.startswith("SELECT * FROM tasks WHERE id=%s FOR UPDATE"):
                    t = db.tasks.get(params[0])
                    return _Cur(row=dict(t) if t else None)
                if s.startswith("SELECT id, user_id FROM tasks WHERE status='PROCESSING'"):
                    now = params[0]
                    rows = [
                        {"id": t["id"], "user_id": t["user_id"]}
                        for t in db.tasks.values()
                        if t["status"] == "PROCESSING" and (t["lease_expires_at"] is None or t["lease_expires_at"] <= now)
                    ]
                    return _Cur(rows=rows)
                if s.startswith("UPDATE tasks SET status='CANCELLED', failure_category='USER_CANCELLED', failure_code='USER_CANCELLED'"):
                    now, tid = params
                    t = db.tasks[tid]
                    t["status"] = "CANCELLED"
                    t["failure_category"] = "USER_CANCELLED"
                    t["failure_code"] = "USER_CANCELLED"
                    t["finished_at"] = now
                    t["lease_owner"] = None
                    t["lease_expires_at"] = None
                    return _Cur()
                if s.startswith("UPDATE tasks SET status='CANCELLED', failure_category='USER_CANCELLED', failure_code='DELETION_REQUESTED'"):
                    now, tid = params
                    t = db.tasks[tid]
                    t["status"] = "CANCELLED"
                    t["failure_category"] = "USER_CANCELLED"
                    t["failure_code"] = "DELETION_REQUESTED"
                    t["finished_at"] = now
                    return _Cur()
                if s.startswith("UPDATE tasks SET status='QUEUED', stage='QUEUED', retry_count=%s"):
                    if "requested_model_provider_id=%s" in s:
                        retry_count, cooldown, mpid, asr_pid, bucket, amount, now, tid = params
                        t = db.tasks[tid]
                        t["requested_model_provider_id"] = mpid
                        t["requested_asr_provider_id"] = asr_pid
                    else:
                        retry_count, cooldown, bucket, amount, now, tid = params
                        t = db.tasks[tid]
                    t["status"] = "QUEUED"
                    t["stage"] = "QUEUED"
                    t["retry_count"] = retry_count
                    t["cooldown_until"] = cooldown
                    t["billing_bucket"] = bucket
                    t["billing_amount"] = amount
                    t["failure_category"] = None
                    t["failure_code"] = None
                    t["submitted_at"] = now
                    t["started_at"] = None
                    t["finished_at"] = None
                    return _Cur()
                if s.startswith("UPDATE tasks SET status=%s, stage=%s, failure_category=%s"):
                    status, stage, cat, code, now, tid = params
                    t = db.tasks[tid]
                    t["status"] = status
                    t["stage"] = stage
                    t["failure_category"] = cat
                    t["failure_code"] = code
                    t["finished_at"] = now
                    t["lease_owner"] = None
                    t["lease_expires_at"] = None
                    return _Cur()
                if s.startswith("UPDATE tasks SET deletion_requested_at=%s"):
                    now, _now2, tid = params
                    t = db.tasks[tid]
                    t["deletion_requested_at"] = now
                    if t["status"] in ("QUEUED", "PROCESSING"):
                        t["status"] = "CANCELLED"
                        t["finished_at"] = now
                    t["lease_generation"] += 1
                    return _Cur()
                if s.startswith("UPDATE tasks SET lease_generation=lease_generation+1"):
                    db.tasks[params[0]]["lease_generation"] += 1
                    return _Cur()
                if s.startswith("UPDATE task_attempts"):
                    return _Cur()
                if s.startswith("DELETE FROM task_results") or s.startswith("DELETE FROM model_calls"):
                    return _Cur()
                if s.startswith("INSERT INTO media_assets"):
                    db.assets.append({
                        "task_id": params[0],
                        "user_id": params[1],
                        "asset_kind": "ORIGINAL",
                        "storage_key": params[2],
                        "cleanup_state": "REGISTERED",
                    })
                    return _Cur()
                if s.startswith("SELECT 1 FROM media_assets WHERE task_id = %s AND asset_kind = 'ORIGINAL' AND cleanup_state = 'REGISTERED'"):
                    found = any(
                        a["task_id"] == params[0]
                        and a.get("asset_kind", "ORIGINAL") == "ORIGINAL"
                        and a.get("cleanup_state", "REGISTERED") == "REGISTERED"
                        for a in db.assets
                    )
                    return _Cur(row={"?column?": 1} if found else None)
                if s.startswith("SELECT task_id, event_type FROM quota_events"):
                    return _Cur(rows=[])
                if s.startswith("SELECT DISTINCT task_id FROM model_calls"):
                    return _Cur(rows=[])
                if s.startswith("SELECT DISTINCT task_id FROM media_assets"):
                    if "cleanup_state = 'REGISTERED'" in s:
                        tids = set(params[0])
                        return _Cur(rows=[{"task_id": a["task_id"]} for a in db.assets if a["task_id"] in tids and a.get("cleanup_state", "REGISTERED") == "REGISTERED"])
                    return _Cur(rows=[])
                raise AssertionError(f"Unexpected SQL: {s}")

        @contextmanager
        def _ctx():
            snapshot = copy.deepcopy((db.users, db.tasks, db.assets, db.ledger, db.codes, db.claims, db.claim_emails, db.limits))
            try:
                yield _Conn()
                db.commits += 1
            except BaseException:
                db.users, db.tasks, db.assets, db.ledger, db.codes, db.claims, db.claim_emails, db.limits = snapshot
                raise

        return _ctx()


def _stub_model_choices(monkeypatch, *, video_pid=None, asr_pid=None):
    def _validate(_conn, _uid, _role, cat, _m, _p, optional=False, allow_global_default=True):
        return ("gpt-test", video_pid) if cat == "video" else (None, asr_pid)

    monkeypatch.setattr(ingest_service.model_provider_service, "validate_user_model_choice", _validate)
    monkeypatch.setattr(task_service.model_provider_service, "validate_user_model_choice", _validate)
    monkeypatch.setattr(
        task_service.model_provider_service,
        "available_models_from_connection",
        lambda _conn, _uid, _role: {"video": {"providers": []}, "asr": {"providers": []}},
    )
    monkeypatch.setattr(
        task_service.model_provider_service,
        "is_task_model_enabled",
        lambda _conn, _task: True,
    )


# ---------------------------------------------------------------------------
# Hybrid credit engine tests
# ---------------------------------------------------------------------------


def test_charge_byok_and_admin_free(monkeypatch):
    db = _FakeBillingDB()
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "true")
    config.reset_settings_cache()

    unverified = db.add_user("byok@example.com", verified=False, trial_credits=0, paid_credits=0)
    admin = db.add_user("admin@example.com", role="ADMIN", verified=False, trial_credits=0, paid_credits=0)
    t1 = db.add_task(unverified["id"])
    t2 = db.add_task(admin["id"])

    with db.connect() as conn:
        assert quota_service.charge_for_task_enqueue(conn, unverified["id"], t1["id"], uses_global=False, duration_seconds=3600) == ("NONE", 0)
        assert quota_service.charge_for_task_enqueue(conn, admin["id"], t2["id"], uses_global=True, duration_seconds=3600) == ("NONE", 0)
    assert db.ledger == {}
    config.reset_settings_cache()


def test_charge_global_priority_duration_gate_and_errors(monkeypatch):
    db = _FakeBillingDB()
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "true")
    monkeypatch.setenv("TRIAL_MAX_DURATION_SECONDS", "900")
    config.reset_settings_cache()

    unverified = db.add_user("nv@example.com", verified=False, trial_credits=1, paid_credits=1)
    t_nv = db.add_task(unverified["id"])
    with db.connect() as conn:
        with pytest.raises(errors.AppError) as exc:
            quota_service.charge_for_task_enqueue(conn, unverified["id"], t_nv["id"], uses_global=True, duration_seconds=60)
    assert exc.value.code == "EMAIL_NOT_VERIFIED"
    assert exc.value.status == 403

    # Trial preferred over paid when duration <= 900
    u = db.add_user("u@example.com", verified=True, trial_credits=1, paid_credits=2)
    t1 = db.add_task(u["id"])
    with db.connect() as conn:
        assert quota_service.charge_for_task_enqueue(conn, u["id"], t1["id"], uses_global=True, duration_seconds=900) == ("TRIAL", 1)
    assert db.users[u["id"]]["trial_credits"] == 0
    assert db.users[u["id"]]["paid_credits"] == 2
    assert db.ledger[f"spend:{t1['id']}"]["event_type"] == "SPEND_TRIAL"

    # When trial exhausted, charges PAID even for short videos
    t2 = db.add_task(u["id"])
    with db.connect() as conn:
        assert quota_service.charge_for_task_enqueue(conn, u["id"], t2["id"], uses_global=True, duration_seconds=60) == ("PAID", 1)
    assert db.users[u["id"]]["paid_credits"] == 1

    # When both trial & paid exist but duration > 900, charges PAID (preserves trial)
    db.users[u["id"]]["trial_credits"] = 1
    t3 = db.add_task(u["id"])
    with db.connect() as conn:
        assert quota_service.charge_for_task_enqueue(conn, u["id"], t3["id"], uses_global=True, duration_seconds=901) == ("PAID", 1)
    assert db.users[u["id"]]["trial_credits"] == 1
    assert db.users[u["id"]]["paid_credits"] == 0

    # When only trial exists and duration > 900 -> 403 TRIAL_DURATION_EXCEEDED
    t4 = db.add_task(u["id"])
    with db.connect() as conn:
        with pytest.raises(errors.AppError) as exc:
            quota_service.charge_for_task_enqueue(conn, u["id"], t4["id"], uses_global=True, duration_seconds=1200)
    assert exc.value.code == "TRIAL_DURATION_EXCEEDED"
    assert exc.value.status == 403

    # URL task (duration None) uses TRIAL
    with db.connect() as conn:
        assert quota_service.charge_for_task_enqueue(conn, u["id"], t4["id"], uses_global=True, duration_seconds=None) == ("TRIAL", 1)
    assert db.users[u["id"]]["trial_credits"] == 0

    # No credits left -> 402 INSUFFICIENT_CREDITS
    t5 = db.add_task(u["id"])
    with db.connect() as conn:
        with pytest.raises(errors.AppError) as exc:
            quota_service.charge_for_task_enqueue(conn, u["id"], t5["id"], uses_global=True, duration_seconds=60)
    assert exc.value.code == "INSUFFICIENT_CREDITS"
    assert exc.value.status == 402
    config.reset_settings_cache()


def test_format_quota_fields():
    now = datetime.now(timezone.utc)
    q = quota_service.format_quota(
        {"role": "USER", "trial_credits": 1, "paid_credits": 4, "email_verified_at": now},
        now,
    )
    assert q == {
        "credits": 5,
        "unlimited": False,
        "recovery_seconds": None,
        "trial_credits": 1,
        "paid_credits": 4,
        "email_verified": True,
    }
    admin_q = quota_service.format_quota(
        {"role": "ADMIN", "trial_credits": 0, "paid_credits": 0, "email_verified_at": None},
        now,
    )
    assert admin_q["credits"] is None
    assert admin_q["unlimited"] is True


def test_ingest_precheck_blocks_s3_upload_and_cleans_up_on_error(monkeypatch, tmp_path):
    db = _FakeBillingDB()
    global_pid = db.add_provider(scope="global")
    u = db.add_user("poor@example.com", verified=True, trial_credits=0, paid_credits=0)
    _stub_model_choices(monkeypatch, video_pid=global_pid)
    monkeypatch.setattr(ingest_service.database, "connect", db.connect)
    monkeypatch.setattr(
        ingest_service,
        "probe_media",
        lambda _path, filename=None: SimpleNamespace(container="mp4", duration_seconds=120.0, has_audio=True),
    )

    sample = tmp_path / "demo.mp4"
    sample.write_bytes(b"fake")
    uploaded: list[str] = []
    deleted: list[str] = []
    monkeypatch.setattr(ingest_service.storage, "upload_file", lambda _p, key, content_type=None: uploaded.append(key))
    monkeypatch.setattr(ingest_service.storage, "delete_object", lambda key: deleted.append(key) or True)

    with pytest.raises(errors.AppError) as exc:
        ingest_service.finalize_local_upload(u["id"], sample, "demo.mp4")
    assert exc.value.code == "INSUFFICIENT_CREDITS"
    assert uploaded == []  # must NOT upload to S3!

    # Now grant 1 paid credit and simulate failure during media_assets insert -> S3 object deleted!
    db.users[u["id"]]["paid_credits"] = 1
    orig_connect = db.connect

    @contextmanager
    def failing_on_asset(bounded=True):
        with orig_connect(bounded=bounded) as conn:
            orig_exec = conn.execute

            def wrapped_exec(sql, params=()):
                if "INSERT INTO media_assets" in sql:
                    raise RuntimeError("db exploded")
                return orig_exec(sql, params)

            conn.execute = wrapped_exec
            yield conn

    monkeypatch.setattr(ingest_service.database, "connect", failing_on_asset)
    with pytest.raises(RuntimeError, match="db exploded"):
        ingest_service.finalize_local_upload(u["id"], sample, "demo.mp4")
    assert len(uploaded) == 1
    assert deleted == uploaded


def test_refund_lifecycle_cancel_fail_delete_lease_loss_and_retry(monkeypatch):
    db = _FakeBillingDB()
    global_pid = db.add_provider(scope="global")
    u = db.add_user("life@example.com", verified=True, trial_credits=0, paid_credits=1)
    _stub_model_choices(monkeypatch, video_pid=global_pid)
    monkeypatch.setattr(task_service.database, "connect", db.connect)
    monkeypatch.setattr(cleanup_service.database, "connect", db.connect)
    monkeypatch.setattr(task_queue.database, "connect", db.connect)

    # 1. Cancel task refunds TRIAL credit atomically (and idempotently)
    t_cancel = db.add_task(u["id"], status="QUEUED", billing_bucket="TRIAL", billing_amount=1, model_provider_id=global_pid)
    task_service.cancel_task(t_cancel["id"], u["id"])
    assert db.users[u["id"]]["trial_credits"] == 1
    assert db.tasks[t_cancel["id"]]["status"] == "CANCELLED"
    # Second refund call is a no-op
    with db.connect() as conn:
        assert quota_service.refund_task_credits(conn, db.tasks[t_cancel["id"]], reason="dup") is False
    assert db.users[u["id"]]["trial_credits"] == 1

    # 2. USER_INPUT failure (TRIAL_DURATION_EXCEEDED) refunds TRIAL credit
    t_dur = db.add_task(u["id"], status="PROCESSING", billing_bucket="TRIAL", billing_amount=1, model_provider_id=global_pid)
    with db.connect() as conn:
        task_service.finish_locked_attempt(conn, db.users[u["id"]], t_dur, quota_service.utcnow(), "USER_INPUT", "TRIAL_DURATION_EXCEEDED")
    assert db.users[u["id"]]["trial_credits"] == 2
    assert db.tasks[t_dur["id"]]["failure_code"] == "TRIAL_DURATION_EXCEEDED"

    # 3. Deleted provider FK (requested_model_provider_id=None) fails closed with MODEL_DISABLED (never switches to global)
    db.assets.append({"task_id": t_dur["id"], "user_id": u["id"], "asset_kind": "ORIGINAL", "storage_key": "k/dur", "cleanup_state": "REGISTERED"})
    db.tasks[t_dur["id"]]["duration_seconds"] = 1200.0
    db.tasks[t_dur["id"]]["status"] = "FAILED"
    db.tasks[t_dur["id"]]["requested_model_provider_id"] = None
    with pytest.raises(errors.ConflictError) as exc_md:
        task_service.request_retry(t_dur["id"], u["id"])
    assert exc_md.value.code == "MODEL_DISABLED"

    # Restoring original provider allows retry; duration > 900 skips TRIAL and charges PAID
    db.tasks[t_dur["id"]]["requested_model_provider_id"] = global_pid
    task_service.request_retry(t_dur["id"], u["id"])
    assert db.tasks[t_dur["id"]]["retry_count"] == 1
    assert db.tasks[t_dur["id"]]["billing_bucket"] == "PAID"
    assert db.tasks[t_dur["id"]]["requested_model_provider_id"] == global_pid
    assert db.users[u["id"]]["paid_credits"] == 0
    assert db.users[u["id"]]["trial_credits"] == 2
    assert f"spend:{t_dur['id']}:r1" in db.ledger

    # 4. Delete active task refunds PAID credit back to PAID bucket using :r1 key
    cleanup_service.request_delete(t_dur["id"], u["id"])
    assert db.users[u["id"]]["paid_credits"] == 1
    assert f"refund:{t_dur['id']}:r1" in db.ledger

    # 5. recover_expired_leases refunds deletion-requested PROCESSING task
    t_del = db.add_task(
        u["id"],
        status="PROCESSING",
        billing_bucket="PAID",
        billing_amount=1,
        deletion_requested_at=quota_service.utcnow(),
        lease_expires_at=quota_service.utcnow() - timedelta(seconds=10),
    )
    recovered = task_queue.recover_expired_leases()
    assert str(t_del["id"]) in recovered
    assert db.users[u["id"]]["paid_credits"] == 2

    # 6. _block_reason no longer blocks on legacy credits_available == 0
    legacy_zero = db.add_user("zero@example.com", credits_available=0)
    t_q = db.add_task(legacy_zero["id"], status="QUEUED")
    with db.connect() as conn:
        assert task_queue._block_reason(conn, legacy_zero, t_q, quota_service.utcnow()) is None


def test_worker_url_trial_duration_gate(monkeypatch, tmp_path):
    monkeypatch.setenv("TRIAL_MAX_DURATION_SECONDS", "900")
    config.reset_settings_cache()

    captured_limits: list[float | None] = []

    class _FakeProvider:
        platform = "youtube"
        display_name = "YouTube"

        def fetch(self, parsed, work_dir, combine_visual, checkpoint, max_duration_seconds=None):
            captured_limits.append(max_duration_seconds)
            return FetchedSource(
                display_filename="long.mp4",
                duration_seconds=1200.0,
                evidence_mode=AUDIO_ONLY,
                has_audio=True,
                media_path=None,
                transcript=None,
            )

    monkeypatch.setattr(worker_pipeline, "get_provider", lambda _p: _FakeProvider())
    ctx = SimpleNamespace(
        id=uuid4(),
        generation=1,
        cancelled=SimpleNamespace(is_set=lambda: False),
        checkpoint=lambda: True,
        set_stage=lambda _s: None,
        fenced_write=lambda fn: None,
    )
    task = {
        "id": ctx.id,
        "source_type": "URL",
        "source_platform": "youtube",
        "source_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "billing_bucket": "TRIAL",
        "output_language": "zh",
        "note_style": "detailed",
    }
    with pytest.raises(SourceError) as exc:
        worker_pipeline._prepare_evidence(ctx, None, task, None, tmp_path)
    assert exc.value.code == "TRIAL_DURATION_EXCEEDED"
    assert exc.value.status == 422
    assert captured_limits == [900.0]
    config.reset_settings_cache()


def test_url_providers_reject_trial_duration_before_download(monkeypatch, tmp_path):
    from types import ModuleType
    import sys
    from app.sources import bilibili, youtube

    monkeypatch.setenv("MEDIA_MAX_DURATION_SECONDS", "7200")
    config.reset_settings_cache()

    # YouTube: fails on metadata before calling _fetch_platform_subtitles or downloading
    called_sub = False
    fake_yt_dlp = ModuleType("yt_dlp")
    fake_yt_dlp_utils = ModuleType("yt_dlp.utils")

    class _FakeDownloadError(Exception):
        pass

    class _FakeYoutubeDL:
        def __init__(self, *_a, **_kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def extract_info(self, *_a, **_kw):
            return {"duration": 1200, "live_status": "not_live", "formats": []}

    fake_yt_dlp.YoutubeDL = _FakeYoutubeDL
    fake_yt_dlp_utils.DownloadError = _FakeDownloadError
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_yt_dlp)
    monkeypatch.setitem(sys.modules, "yt_dlp.utils", fake_yt_dlp_utils)
    monkeypatch.setattr(youtube, "_fetch_platform_subtitles", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not fetch subtitles")))
    yt = youtube.YouTubeProvider()
    parsed_yt = yt.parse_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    with pytest.raises(SourceError) as exc_yt:
        yt.fetch(parsed_yt, tmp_path, max_duration_seconds=900.0)
    assert exc_yt.value.code == "TRIAL_DURATION_EXCEEDED"
    assert exc_yt.value.status == 422

    # Bilibili: fails on view metadata before instantiating extractor
    fake_bili_mod = ModuleType("yt_dlp.extractor.bilibili")

    class _FakeBiliIE:
        def __init__(self, *_a, **_kw):
            raise AssertionError("must not instantiate BiliBiliIE")

    fake_bili_mod.BiliBiliIE = _FakeBiliIE
    monkeypatch.setitem(sys.modules, "yt_dlp.extractor", ModuleType("yt_dlp.extractor"))
    monkeypatch.setitem(sys.modules, "yt_dlp.extractor.bilibili", fake_bili_mod)
    monkeypatch.setattr(
        bilibili,
        "_read_json",
        lambda *_a, **_kw: ({"code": 0, "data": {"bvid": "BV1xx411c7mD", "rights": {}, "pages": [{"page": 1, "cid": 123, "duration": 1200}]}}, 100),
    )
    bili = bilibili.BilibiliProvider()
    parsed_bili = bili.parse_url("https://www.bilibili.com/video/BV1xx411c7mD/?p=1")
    with pytest.raises(SourceError) as exc_bili:
        bili.fetch(parsed_bili, tmp_path, max_duration_seconds=900.0)
    assert exc_bili.value.code == "TRIAL_DURATION_EXCEEDED"
    assert exc_bili.value.status == 422
    assert not called_sub
    config.reset_settings_cache()


def test_submit_url_task_enforces_trial_recent_fail_limit(monkeypatch):
    db = _FakeBillingDB()
    global_pid = db.add_provider(scope="global")
    u = db.add_user("urltry@example.com", verified=True, trial_credits=1, paid_credits=0)
    _stub_model_choices(monkeypatch, video_pid=global_pid)
    monkeypatch.setattr(ingest_service.database, "connect", db.connect)
    monkeypatch.setattr(
        ingest_service,
        "resolve_url",
        lambda _url: (
            SimpleNamespace(platform="youtube"),
            SimpleNamespace(canonical_url="https://www.youtube.com/watch?v=dQw4w9WgXcQ", display_name="yt", meta={}),
        ),
    )
    orig_connect = db.connect

    @contextmanager
    def fake_connect(bounded=True):
        with orig_connect(bounded=bounded) as conn:
            orig_exec = conn.execute

            def wrapped_exec(sql, params=()):
                s = " ".join(sql.split())
                if s.startswith("SELECT id, role, paid_credits FROM users WHERE id = %s FOR UPDATE"):
                    row = db.users.get(params[0])
                    return _Cur(row={"id": row["id"], "role": row["role"], "paid_credits": row["paid_credits"]} if row else None)
                if "FROM task_attempts ta" in s:
                    return _Cur(row={"n": 3})
                return orig_exec(sql, params)

            conn.execute = wrapped_exec
            yield conn

    monkeypatch.setattr(ingest_service.database, "connect", fake_connect)
    with pytest.raises(errors.RateLimitError) as exc:
        ingest_service.submit_url_task(u["id"], "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
    assert exc.value.code == "TRIAL_RATE_LIMITED"
    assert exc.value.status == 429


def test_list_admin_tasks_includes_credit_events(monkeypatch):
    tid = uuid4()
    uid = uuid4()
    now = datetime.now(timezone.utc)

    class _Conn:
        def execute(self, sql: str, params=()):
            s = " ".join(sql.split())
            if "FROM tasks t JOIN users u" in s:
                return _Cur(rows=[{
                    "id": tid,
                    "user_id": uid,
                    "source_type": "LOCAL",
                    "source_platform": None,
                    "status": "CANCELLED",
                    "stage": "QUEUED",
                    "billing_bucket": "TRIAL",
                    "billing_amount": 1,
                    "created_at": now,
                    "submitted_at": now,
                    "started_at": None,
                    "finished_at": now,
                    "failure_category": "USER_CANCELLED",
                    "failure_code": "USER_CANCELLED",
                    "retry_count": 0,
                    "credits_available": 1,
                    "trial_credits": 1,
                    "paid_credits": 0,
                    "role": "USER",
                    "queue_seconds": 0.0,
                    "processing_seconds": None,
                }])
            if "FROM quota_events" in s:
                return _Cur(rows=[])
            if "FROM credit_ledger" in s:
                return _Cur(rows=[{"task_id": tid, "event_type": "SPEND_TRIAL", "delta": -1, "bucket": "TRIAL", "meta": {}, "created_at": now}])
            if "FROM model_calls" in s:
                return _Cur(rows=[])
            raise AssertionError(f"Unexpected SQL: {s}")

    @contextmanager
    def fake_connect(bounded=True):
        yield _Conn()

    monkeypatch.setattr(task_service.database, "connect", fake_connect)
    rows = task_service.list_admin_tasks(uuid4(), "ADMIN", "127.0.0.1")
    assert len(rows) == 1
    assert rows[0]["credit_events"][0]["event_type"] == "SPEND_TRIAL"


def test_dual_balance_upgrade_trial_to_paid_and_retry_guard(monkeypatch):
    db = _FakeBillingDB()
    global_pid = db.add_provider(scope="global")
    u = db.add_user("dual@example.com", verified=True, trial_credits=0, paid_credits=1)
    _stub_model_choices(monkeypatch, video_pid=global_pid)
    monkeypatch.setattr(task_service.database, "connect", db.connect)

    t = db.add_task(u["id"], status="PROCESSING", billing_bucket="TRIAL", billing_amount=1, model_provider_id=global_pid)
    stale_t = dict(t)
    with db.connect() as conn:
        assert quota_service.upgrade_trial_task_to_paid(conn, stale_t) is True
        # Idempotent replay with stale TRIAL snapshot does not double-charge PAID
        assert quota_service.upgrade_trial_task_to_paid(conn, stale_t) is True
    assert db.tasks[t["id"]]["billing_bucket"] == "PAID"
    assert db.users[u["id"]]["trial_credits"] == 1
    assert db.users[u["id"]]["paid_credits"] == 0
    assert f"spend:{t['id']}:upgrade" in db.ledger
    assert f"refund:{t['id']}:upgrade" in db.ledger

    # Subsequent failure refunds PAID (not TRIAL!)
    with db.connect() as conn:
        assert quota_service.refund_task_credits(conn, db.tasks[t["id"]], reason="EXTERNAL_TIMEOUT") is True
    assert db.users[u["id"]]["paid_credits"] == 1
    assert db.users[u["id"]]["trial_credits"] == 1

    # prefer_paid=True charges PAID even when TRIAL is available
    t2 = db.add_task(u["id"], status="QUEUED", model_provider_id=global_pid)
    with db.connect() as conn:
        assert quota_service.charge_for_task_enqueue(conn, u["id"], t2["id"], uses_global=True, duration_seconds=60, prefer_paid=True) == ("PAID", 1)
    assert db.users[u["id"]]["paid_credits"] == 0
    assert db.users[u["id"]]["trial_credits"] == 1

    # Trial-only retry of TRIAL_DURATION_EXCEEDED is blocked with ConflictError
    db.assets.append({"task_id": t2["id"], "user_id": u["id"], "asset_kind": "ORIGINAL", "storage_key": "k/t2", "cleanup_state": "REGISTERED"})
    db.tasks[t2["id"]]["status"] = "FAILED"
    db.tasks[t2["id"]]["failure_code"] = "TRIAL_DURATION_EXCEEDED"
    with pytest.raises(errors.ConflictError) as exc:
        task_service.request_retry(t2["id"], u["id"])
    assert exc.value.code == "TRIAL_DURATION_EXCEEDED"


def test_byok_omitted_asr_does_not_fall_back_to_global_asr(monkeypatch):
    from app.services import model_provider_service

    global_asr_pid = str(uuid4())
    monkeypatch.setattr(
        model_provider_service,
        "available_models_from_connection",
        lambda _c, _u, _r: {
            "asr": {
                "providers": [{"provider_id": global_asr_pid, "scope": "global", "models": ["whisper-1"]}],
                "default": {"provider_id": global_asr_pid, "model_id": "whisper-1"},
            }
        },
    )
    # Default (allow_global_default=True) still picks global ASR
    assert model_provider_service.validate_user_model_choice(None, uuid4(), "USER", "asr", None, None, optional=True) == (
        "whisper-1",
        uuid4().__class__(global_asr_pid),
    )
    # BYOK video path (allow_global_default=False) must NOT silently attach global ASR
    assert model_provider_service.validate_user_model_choice(
        None, uuid4(), "USER", "asr", None, None, optional=True, allow_global_default=False
    ) == (None, None)


def test_deleted_provider_never_falls_back_to_global(monkeypatch):
    from app.services import model_provider_service, provider_factory

    monkeypatch.setattr(
        provider_factory.database,
        "connect",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("must not query DB when provider_id is None")),
    )
    assert provider_factory._load_provider_for_task("video", None, "gpt-test", uuid4()) is None
    assert provider_factory._load_provider_for_task("asr", None, "whisper-1", uuid4()) is None

    class _Conn:
        def execute(self, *_a, **_kw):
            return _Cur(row={"role": "USER"})

    monkeypatch.setattr(
        model_provider_service,
        "available_models_from_connection",
        lambda *_a: (_ for _ in ()).throw(AssertionError("must return False immediately")),
    )
    assert model_provider_service.is_task_model_enabled(_Conn(), {"user_id": uuid4(), "requested_model": "gpt-test", "requested_model_provider_id": None}) is False


def test_finalize_local_upload_enforces_trial_size_and_prefer_paid(monkeypatch, tmp_path):
    db = _FakeBillingDB()
    global_pid = db.add_provider(scope="global")
    u_trial = db.add_user("ft@example.com", verified=True, trial_credits=1, paid_credits=0)
    u_dual = db.add_user("fd@example.com", verified=True, trial_credits=1, paid_credits=1)
    _stub_model_choices(monkeypatch, video_pid=global_pid)
    monkeypatch.setenv("TRIAL_MAX_UPLOAD_BYTES", "1024")
    config.reset_settings_cache()
    monkeypatch.setattr(ingest_service.database, "connect", db.connect)
    monkeypatch.setattr(ingest_service, "probe_media", lambda _p, filename=None: SimpleNamespace(container="mp4", duration_seconds=60.0, has_audio=True))
    monkeypatch.setattr(ingest_service.storage, "upload_file", lambda *_a, **_kw: None)
    big = tmp_path / "big.mp4"
    big.write_bytes(b"x" * 1025)

    # Trial-only user blocked before upload
    with pytest.raises(errors.InputError) as exc:
        ingest_service.finalize_local_upload(u_trial["id"], big, "big.mp4")
    assert exc.value.code == "TRIAL_FILE_TOO_LARGE"
    assert exc.value.status == 413

    # Dual-balance user charges PAID instead of TRIAL
    res = ingest_service.finalize_local_upload(u_dual["id"], big, "big.mp4")
    assert res["billing_bucket"] == "PAID"
    assert db.users[u_dual["id"]]["trial_credits"] == 1
    assert db.users[u_dual["id"]]["paid_credits"] == 0
    config.reset_settings_cache()


# ---------------------------------------------------------------------------
# Redemption code & admin credit tests
# ---------------------------------------------------------------------------


def test_redemption_code_format_and_lifecycle(monkeypatch):
    db = _FakeBillingDB()
    monkeypatch.setenv("AUTH_ACCOUNT_LIMIT", "10")
    monkeypatch.setenv("AUTH_SOURCE_LIMIT", "20")
    config.reset_settings_cache()
    monkeypatch.setattr(redemption_service.database, "connect", db.connect)

    raw, prefix = redemption_service.generate_raw_code()
    assert raw.startswith("VSA-") and len(raw.split("-")) == 4
    assert prefix == raw[:8]
    for ambiguous in ("I", "O", "0", "1"):
        assert ambiguous not in raw[4:]

    admin = db.add_user("adm@example.com", role="ADMIN")
    u1 = db.add_user("u1@example.com")
    u2 = db.add_user("u2@example.com")

    generated = redemption_service.generate_codes(count=1, credits=5, max_uses=1, expires_in_days=30, note="vip", created_by_user_id=admin["id"])
    code_plain = generated[0]["code"]
    code_id = generated[0]["id"]
    assert "code_hash" not in generated[0]

    # Redeem with lowercase & extra spaces
    res = redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u1["id"]), f"  {code_plain.lower()}  ")
    assert res["credits_granted"] == 5
    assert res["paid_credits"] == 5
    assert db.users[u1["id"]]["paid_credits"] == 5

    # Exhausted for u2 (commits failure count!)
    before = db.commits
    with pytest.raises(errors.AppError) as exc:
        redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u2["id"]), code_plain)
    assert exc.value.code == "CODE_EXHAUSTED"
    assert db.commits > before

    # Duplicate claim on multi-use code after user changed email must NOT pollute redemption_claim_emails
    gen2 = redemption_service.generate_codes(count=1, credits=3, max_uses=5)
    redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u1["id"]), gen2[0]["code"])
    db.users[u1["id"]]["email_normalized"] = "u1-changed@example.com"
    with pytest.raises(errors.AppError) as exc:
        redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u1["id"]), gen2[0]["code"])
    assert exc.value.code == "CODE_ALREADY_CLAIMED"
    cid2 = next(cid for cid in db.codes if str(cid) == gen2[0]["id"])
    assert (cid2, security.subject_digest("u1-changed@example.com")) not in db.claim_emails
    db.users[u1["id"]]["email_normalized"] = "u1@example.com"

    # Deleting user and re-registering same email cannot re-claim same multi-use code
    u1_clone = db.add_user("u1@example.com")
    with pytest.raises(errors.AppError) as exc_email_dup:
        redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u1_clone["id"]), gen2[0]["code"])
    assert exc_email_dup.value.code == "CODE_ALREADY_CLAIMED"

    # Disable code rejects further redemption
    redemption_service.disable_code(gen2[0]["id"] if not isinstance(gen2[0]["id"], str) else next(cid for cid, c in db.codes.items() if str(cid) == gen2[0]["id"]))
    with pytest.raises(errors.AppError) as exc:
        redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u2["id"]), gen2[0]["code"])
    assert exc.value.code == "CODE_DISABLED"

    # Expired code rejected
    gen3 = redemption_service.generate_codes(count=1, credits=2, max_uses=2)
    cid3 = next(cid for cid in db.codes if str(cid) == gen3[0]["id"])
    db.codes[cid3]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=10)
    with pytest.raises(errors.AppError) as exc:
        redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u2["id"]), gen3[0]["code"])
    assert exc.value.code == "CODE_EXPIRED"

    # Invalid code commits failure
    before = db.commits
    with pytest.raises(errors.AppError) as exc:
        redemption_service.redeem_code(_make_request(), SimpleNamespace(id=u2["id"]), "VSA-ZZZZ-ZZZZ-ZZZZ")
    assert exc.value.code == "INVALID_CODE"
    assert db.commits > before

    # Admin grant credits + negative balance guard + idempotency
    grant1 = redemption_service.admin_grant_credits(user_id=u2["id"], bucket="PAID", delta=10, note="manual", actor_id=admin["id"], idempotency_key="k-1")
    assert grant1["applied"] is True and grant1["paid_credits"] == 10
    grant_dup = redemption_service.admin_grant_credits(user_id=u2["id"], bucket="PAID", delta=10, note="manual", actor_id=admin["id"], idempotency_key="k-1")
    assert grant_dup["applied"] is False and grant_dup["paid_credits"] == 10
    with pytest.raises(errors.ConflictError) as exc_idem:
        redemption_service.admin_grant_credits(user_id=u1["id"], bucket="PAID", delta=10, note="manual", actor_id=admin["id"], idempotency_key="k-1")
    assert exc_idem.value.code == "IDEMPOTENCY_KEY_CONFLICT"
    with pytest.raises(errors.ConflictError) as exc_bucket:
        redemption_service.admin_grant_credits(user_id=u2["id"], bucket="TRIAL", delta=10, note="manual", actor_id=admin["id"], idempotency_key="k-1")
    assert exc_bucket.value.code == "IDEMPOTENCY_KEY_CONFLICT"
    with pytest.raises(errors.ConflictError) as exc_delta:
        redemption_service.admin_grant_credits(user_id=u2["id"], bucket="PAID", delta=99, note="manual", actor_id=admin["id"], idempotency_key="k-1")
    assert exc_delta.value.code == "IDEMPOTENCY_KEY_CONFLICT"
    with pytest.raises(errors.ConflictError):
        redemption_service.admin_grant_credits(user_id=u2["id"], bucket="PAID", delta=-99)

    # Account credits ledger pagination
    acct = redemption_service.get_account_credits(u1["id"], limit=1, offset=0)
    assert acct["total"] == 2 and len(acct["ledger"]) == 1
    assert acct["paid_credits"] == 8
    config.reset_settings_cache()


def test_admin_endpoints_reject_non_admin():
    app = create_app()
    non_admin = auth_service.Principal(
        id=uuid4(),
        email="user@example.com",
        username="user",
        role="USER",
        theme_preference="system",
        language_preference="zh",
        session_id=uuid4(),
    )
    app.dependency_overrides[auth_service.current_user] = lambda: non_admin
    app.dependency_overrides[auth_service.mutation_user] = lambda: non_admin
    client = TestClient(app)
    assert client.get("/admin/codes").status_code == 403
    assert client.post("/admin/codes", json={"count": 1, "credits": 5}).status_code == 403
    assert client.get("/admin/users").status_code == 403
    assert client.post(f"/admin/users/{uuid4()}/credits", json={"bucket": "PAID", "delta": 5}).status_code == 403


def test_cli_codes_and_grant_credits(monkeypatch, capsys):
    db = _FakeBillingDB()
    u = db.add_user("alice@example.com", paid_credits=0)
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    config.reset_settings_cache()
    monkeypatch.setattr(cli.database, "connect", db.connect)
    monkeypatch.setattr(cli.database, "close_pool", lambda: None)
    monkeypatch.setattr(redemption_service.database, "connect", db.connect)

    assert cli.main(["generate-codes", "--count", "2", "--credits", "10", "--max-uses", "1", "--note", "cli"]) == 0
    out = capsys.readouterr().out
    assert "VSA-" in out and "credits=10" in out

    assert cli.main(["list-codes"]) == 0
    assert "ACTIVE" in capsys.readouterr().out

    assert cli.main(["grant-credits", "alice@example.com", "--credits", "7", "--bucket", "PAID", "--idempotency-key", "cli-1"]) == 0
    assert db.users[u["id"]]["paid_credits"] == 7
    assert "applied" in capsys.readouterr().out

    assert cli.main(["grant-credits", "alice@example.com", "--credits", "7", "--bucket", "PAID", "--idempotency-key", "cli-1"]) == 0
    assert db.users[u["id"]]["paid_credits"] == 7
    assert "already-applied" in capsys.readouterr().out
    config.reset_settings_cache()


def test_claim_next_locks_user_before_task(monkeypatch):
    events: list[str] = []
    uid = uuid4()
    uid_skipped = uuid4()
    tid_skipped = uuid4()
    tid = uuid4()

    class _Conn:
        def execute(self, sql: str, params=()):
            s = " ".join(sql.split())
            if s.startswith("SELECT count(*) AS n FROM tasks WHERE status='PROCESSING'"):
                return _Cur(row={"n": 0})
            if s.startswith("SELECT t.id, t.user_id FROM tasks t JOIN users u"):
                assert "FOR UPDATE" not in s
                assert "u.disabled_at IS NULL" in s
                assert "NOT EXISTS" in s
                return _Cur(rows=[{"id": tid_skipped, "user_id": uid_skipped}, {"id": tid, "user_id": uid}])
            if s.startswith("SELECT * FROM users WHERE id=%s FOR UPDATE SKIP LOCKED"):
                if params[0] == uid_skipped:
                    events.append("skip_user")
                    return _Cur(row=None)
                events.append("lock_user")
                return _Cur(row={"id": uid, "role": "USER", "disabled_at": None})
            if "FROM tasks WHERE id=%s AND user_id=%s" in s and "FOR UPDATE SKIP LOCKED" in s:
                events.append("lock_task_skip_locked")
                return _Cur(row=None)  # simulate another worker grabbed it
            raise AssertionError(f"Unexpected SQL: {s}")

    @contextmanager
    def fake_connect(bounded=True):
        yield _Conn()

    monkeypatch.setattr(task_queue.database, "connect", fake_connect)
    assert task_queue.claim_next("worker-1") is None
    assert events == ["skip_user", "lock_user", "lock_task_skip_locked"]


def test_user_queued_cap_blocks_non_admin(monkeypatch):
    db = _FakeBillingDB()
    global_pid = db.add_provider(scope="global")
    u = db.add_user("cap@example.com", verified=True, trial_credits=0, paid_credits=20)
    admin = db.add_user("capadm@example.com", role="ADMIN", verified=True)
    for _ in range(ingest_service.MAX_QUEUED_TASKS_PER_USER):
        db.add_task(u["id"], status="QUEUED", model_provider_id=global_pid)
        db.add_task(admin["id"], status="QUEUED", model_provider_id=global_pid)
    with db.connect() as conn:
        with pytest.raises(errors.RateLimitError) as exc:
            ingest_service._enforce_user_queued_cap(conn, u)
        assert exc.value.code == "TOO_MANY_QUEUED_TASKS"
        # ADMIN is exempt from per-user queued cap
        ingest_service._enforce_user_queued_cap(conn, admin)

    # task_service.request_retry also enforces the queued cap for non-ADMIN users
    failed_t = db.add_task(u["id"], status="FAILED", model_provider_id=global_pid)
    db.assets.append({"task_id": failed_t["id"], "user_id": u["id"], "asset_kind": "ORIGINAL", "storage_key": "k/f", "cleanup_state": "REGISTERED"})
    monkeypatch.setattr(task_service.database, "connect", db.connect)
    with pytest.raises(errors.RateLimitError) as exc_retry:
        task_service.request_retry(failed_t["id"], u["id"])
    assert exc_retry.value.code == "TOO_MANY_QUEUED_TASKS"
