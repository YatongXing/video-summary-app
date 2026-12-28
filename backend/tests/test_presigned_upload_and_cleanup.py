"""Unit tests for M4 presigned direct uploads, storage safety, retention cleanup, and poll tuning."""

from __future__ import annotations

from contextlib import contextmanager
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import os
from types import SimpleNamespace
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Response
from fastapi.testclient import TestClient
import pytest

from app.api import health as health_api
from app.core import config, database, errors, migrations, security, storage
from app.main import create_app
from app.services import (
    account_service,
    auth_service,
    cleanup_service,
    ingest_service,
    task_service,
)
from app.worker import pipeline as worker_pipeline
from app.worker import runner as worker_runner


class _Cur:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows if rows is not None else ([] if row is None else [row])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


# ---------------------------------------------------------------------------
# Config urlparse validation & storage safety
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_url", ["https://", "http://", "ftp://r2.example.com", "r2.example.com/bucket"])
def test_validate_s3_public_endpoint_url_rejects_invalid(monkeypatch, bad_url):
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", bad_url)
    config.reset_settings_cache()
    with pytest.raises(ValueError, match="S3_PUBLIC_ENDPOINT_URL"):
        config.validate_settings()
    config.reset_settings_cache()


@pytest.mark.parametrize(
    "bad_key",
    ["", "/leading/slash", "../escape", "uploads/../secret", "uploads\\win", "bad\nkey", "bad\x00key"],
)
def test_validate_object_key_rejects_unsafe_keys(bad_key):
    with pytest.raises(ValueError, match="Invalid object storage key"):
        storage._validate_object_key(bad_key)


def test_presigned_put_url_r2_no_sdk_checksum(monkeypatch):
    monkeypatch.setenv("S3_ENDPOINT_URL", "https://acct.r2.cloudflarestorage.com")
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "https://acct.r2.cloudflarestorage.com")
    monkeypatch.setenv("S3_BUCKET", "vsa-r2")
    monkeypatch.setenv("S3_REGION", "auto")
    monkeypatch.setenv("S3_ACCESS_KEY", "test-ak")
    monkeypatch.setenv("S3_SECRET_KEY", "test-sk")
    monkeypatch.setenv("S3_ADDRESSING_STYLE", "auto")
    config.reset_settings_cache()
    try:
        url = storage.generate_presigned_put_url(
            "uploads/u1/sample.mp4",
            content_type="video/mp4",
            expires_seconds=300,
            content_length=1234,
        )
        lower = url.lower()
        assert "x-amz-sdk-checksum-algorithm" not in lower
        assert "x-amz-checksum-" not in lower
    finally:
        config.reset_settings_cache()


def test_presigned_put_url_uses_public_endpoint_and_object_metadata(monkeypatch):
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://object-store:9000")
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "https://r2.example.com")
    monkeypatch.setenv("S3_BUCKET", "test-bucket")
    monkeypatch.setenv("S3_REGION", "auto")
    monkeypatch.setenv("S3_ACCESS_KEY", "ak")
    monkeypatch.setenv("S3_SECRET_KEY", "sk")
    monkeypatch.setenv("S3_ADDRESSING_STYLE", "auto")
    config.reset_settings_cache()

    captured = {}

    class _FakeS3:
        def generate_presigned_url(self, op, Params, ExpiresIn):
            captured["op"] = op
            captured["params"] = Params
            captured["expires"] = ExpiresIn
            return "https://r2.example.com/signed-url"

        def head_object(self, Bucket, Key):
            if Key == "missing.mp4":
                raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
            return {"ContentLength": 1234}

    def fake_boto(service, **kwargs):
        captured["endpoint"] = kwargs.get("endpoint_url")
        captured["signature_version"] = kwargs["config"].signature_version
        return _FakeS3()

    monkeypatch.setattr(storage.boto3, "client", fake_boto)
    url = storage.generate_presigned_put_url(
        "uploads/u1/abc.mp4",
        content_type="video/mp4",
        expires_seconds=300,
        content_length=4096,
    )
    assert url == "https://r2.example.com/signed-url"
    assert captured["endpoint"] == "https://r2.example.com"
    assert captured["signature_version"] == "s3v4"
    assert captured["op"] == "put_object"
    assert captured["params"] == {
        "Bucket": "test-bucket",
        "Key": "uploads/u1/abc.mp4",
        "ContentType": "video/mp4",
        "ContentLength": 4096,
    }
    assert captured["expires"] == 300

    assert storage.object_metadata("missing.mp4") is None
    assert storage.object_metadata("uploads/u1/abc.mp4") == {"ContentLength": 1234}

    # delete_object catches BotoCoreError and returns False
    class _BrokenS3:
        def delete_object(self, **_kw):
            raise BotoCoreError()

    monkeypatch.setattr(storage.boto3, "client", lambda *_a, **_kw: _BrokenS3())
    assert storage.delete_object("uploads/u1/abc.mp4") is False
    config.reset_settings_cache()


# ---------------------------------------------------------------------------
# Stateful fake DB for presign / complete / cleanup / retry / delete_account
# ---------------------------------------------------------------------------


class _FakeUploadDB:
    def __init__(self):
        self.users: dict = {}
        self.intents: dict = {}
        self.tasks: dict = {}
        self.assets: dict = {}
        self.ledger: dict = {}
        self.results: dict = {}
        self.limits: dict = {}
        self.pending_deletes: set[str] = set()
        self.deleted_ttls: list[str] = []

    def add_user(self, *, trial_credits=1, paid_credits=0, verified=True):
        uid = uuid4()
        self.users[uid] = {
            "id": uid,
            "email_normalized": f"{uid.hex[:6]}@example.com",
            "password_hash": security.password_hash("Pass!1234"),
            "role": "USER",
            "email_verified_at": datetime.now(timezone.utc) if verified else None,
            "trial_credits": trial_credits,
            "paid_credits": paid_credits,
            "disabled_at": None,
        }
        return self.users[uid]

    def connect(self, bounded: bool = True):
        db = self

        class _Conn:
            def commit(self):
                pass

            def execute(self, sql: str, params=()):
                s = " ".join(sql.split())
                if "pg_advisory_xact_lock" in s:
                    return _Cur()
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
                if s.startswith("SELECT *, clock_timestamp() AS at FROM auth_limits"):
                    row = dict(db.limits[(params[0], params[1])])
                    row["at"] = datetime.now(timezone.utc)
                    return _Cur(row=row)
                if s.startswith("UPDATE auth_limits SET failure_count=1"):
                    entry = db.limits[(params[0], params[1])]
                    entry["failure_count"] = 1
                    entry["window_started_at"] = datetime.now(timezone.utc)
                    entry["blocked_until"] = None
                    return _Cur()
                if s.startswith("UPDATE auth_limits SET failure_count=failure_count+1"):
                    db.limits[(params[0], params[1])]["failure_count"] += 1
                    return _Cur()
                if s.startswith("SELECT id, role, email_verified_at, paid_credits FROM users WHERE id = %s FOR UPDATE"):
                    u = db.users.get(params[0])
                    return _Cur(
                        row={
                            "id": u["id"],
                            "role": u["role"],
                            "email_verified_at": u["email_verified_at"],
                            "paid_credits": u["paid_credits"],
                        }
                        if u
                        else None
                    )
                if s.startswith("SELECT id, role, paid_credits FROM users WHERE id = %s FOR UPDATE"):
                    u = db.users.get(params[0])
                    return _Cur(row={"id": u["id"], "role": u["role"], "paid_credits": u["paid_credits"]} if u else None)
                if s.startswith("SELECT 1 FROM model_providers WHERE owner_user_id = %s"):
                    return _Cur(row=None)
                if "FROM task_attempts ta" in s:
                    uid, cutoff = params
                    n = sum(
                        1 for t in db.tasks.values()
                        if t["user_id"] == uid
                        and t.get("billing_bucket") == "TRIAL"
                        and t.get("status") == "FAILED"
                        and t.get("failure_category") == "USER_INPUT"
                        and t.get("finished_at") is not None
                        and t["finished_at"] >= cutoff
                    )
                    return _Cur(row={"n": n})
                if s.startswith("SELECT id FROM users WHERE id = %s FOR UPDATE"):
                    u = db.users.get(params[0])
                    return _Cur(row={"id": u["id"]} if u else None)
                if s.startswith("SELECT id, role, email_verified_at, trial_credits, paid_credits FROM users"):
                    u = db.users.get(params[0])
                    return _Cur(row=dict(u) if u else None)
                if s.startswith("SELECT * FROM users WHERE id=%s"):
                    u = db.users.get(params[0])
                    return _Cur(row=dict(u) if u else None)
                if s.startswith("UPDATE users SET trial_credits = trial_credits - 1"):
                    db.users[params[0]]["trial_credits"] -= 1
                    return _Cur()
                if s.startswith("UPDATE users SET paid_credits = paid_credits - 1"):
                    db.users[params[0]]["paid_credits"] -= 1
                    return _Cur()
                if s.startswith("DELETE FROM auth_limits WHERE scope="):
                    return _Cur()
                if s.startswith("DELETE FROM email_verification_codes"):
                    db.deleted_ttls.append("email_verification_codes")
                    return _Cur()
                if s.startswith("DELETE FROM sessions"):
                    db.deleted_ttls.append("sessions")
                    return _Cur()
                if s.startswith("DELETE FROM auth_limits WHERE (scope, subject_hash)"):
                    assert "FOR UPDATE SKIP LOCKED" in s
                    db.deleted_ttls.append("auth_limits")
                    return _Cur()
                if s.startswith("DELETE FROM upload_intents"):
                    assert "object_deleted_at IS NOT NULL" in s
                    db.deleted_ttls.append("upload_intents")
                    return _Cur()
                if s.startswith("DELETE FROM users WHERE id=%s"):
                    uid = params[0]
                    db.users.pop(uid, None)
                    for iid in [k for k, v in db.intents.items() if v.get("user_id") == uid]:
                        db.intents.pop(iid, None)
                    for aid in [k for k, v in db.assets.items() if v.get("user_id") == uid]:
                        db.assets.pop(aid, None)
                    return _Cur()
                if s.startswith("SELECT count(*) AS n, COALESCE(sum(declared_bytes), 0) AS total_bytes FROM upload_intents"):
                    uid, now = params
                    active = [
                        it for it in db.intents.values()
                        if it["user_id"] == uid and it["status"] == "PENDING" and it["expires_at"] > now
                    ]
                    return _Cur(row={"n": len(active), "total_bytes": sum(int(it["declared_bytes"]) for it in active)})
                if s.startswith("INSERT INTO upload_intents"):
                    uid, key, fname, ct, dec_b, max_b, exp = params
                    iid = uuid4()
                    row = {
                        "id": iid,
                        "user_id": uid,
                        "storage_key": key,
                        "filename": fname,
                        "content_type": ct,
                        "declared_bytes": dec_b,
                        "max_bytes": max_b,
                        "status": "PENDING",
                        "expires_at": exp,
                        "object_deleted_at": None,
                    }
                    db.intents[iid] = row
                    return _Cur(row={"id": iid, "expires_at": exp})
                if s.startswith("SELECT * FROM upload_intents WHERE id = %s AND user_id = %s"):
                    it = db.intents.get(params[0])
                    if it and it["user_id"] == params[1]:
                        return _Cur(row=dict(it))
                    return _Cur(row=None)
                if s.startswith("SELECT id, status, storage_key FROM upload_intents"):
                    now = params[0]
                    skip = set(params[1]) if len(params) > 1 else set()
                    return _Cur(rows=[
                        {"id": it["id"], "status": it["status"], "storage_key": it["storage_key"]}
                        for it in sorted(db.intents.values(), key=lambda x: x["expires_at"])
                        if it["id"] not in skip
                        and (
                            (it["status"] == "PENDING" and it["expires_at"] < now)
                            or (it["status"] in ("EXPIRED", "ABORTED") and it.get("object_deleted_at") is None)
                        )
                    ])
                if s.startswith("UPDATE upload_intents SET object_deleted_at = now()"):
                    it = db.intents.get(params[0])
                    if it and it.get("object_deleted_at") is None:
                        it["object_deleted_at"] = datetime.now(timezone.utc)
                    return _Cur()
                if s.startswith("SELECT storage_key FROM upload_intents WHERE user_id=%s"):
                    return _Cur(rows=[
                        {"storage_key": it["storage_key"]}
                        for it in db.intents.values()
                        if it["user_id"] == params[0]
                        and (
                            it["status"] == "PENDING"
                            or (it["status"] in ("EXPIRED", "ABORTED") and it.get("object_deleted_at") is None)
                        )
                    ])
                if s.startswith("UPDATE upload_intents SET status = 'ABORTED'"):
                    it = db.intents.get(params[0])
                    if it and it["status"] == "PENDING":
                        it["status"] = "ABORTED"
                        return _Cur(row={"id": it["id"]})
                    return _Cur(row=None)
                if s.startswith("UPDATE upload_intents SET status = 'EXPIRED'"):
                    it = db.intents.get(params[0])
                    if it and it["status"] == "PENDING" and (len(params) < 2 or it["expires_at"] < params[1]):
                        it["status"] = "EXPIRED"
                        return _Cur(row={"storage_key": it["storage_key"]})
                    return _Cur(row=None)
                if s.startswith("UPDATE upload_intents SET status = 'PENDING', expires_at = LEAST"):
                    it = db.intents.get(params[0])
                    if it and it["status"] == params[1]:
                        it["status"] = "PENDING"
                        it["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
                    return _Cur()
                if s.startswith("UPDATE upload_intents SET status = 'PENDING' WHERE id = %s AND status = 'EXPIRED'"):
                    it = db.intents.get(params[0])
                    if it and it["status"] == "EXPIRED":
                        it["status"] = "PENDING"
                    return _Cur()
                if s.startswith("UPDATE upload_intents SET status = 'COMPLETED'"):
                    db.intents[params[0]]["status"] = "COMPLETED"
                    return _Cur()
                if s.startswith("INSERT INTO tasks"):
                    tid = uuid4()
                    (uid, comb, fname, dur, model, mpid, asr_m, asr_pid, ev, lang, style, extra) = params
                    row = {
                        "id": tid,
                        "user_id": uid,
                        "source_type": "LOCAL",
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
                        "status": "QUEUED",
                        "stage": "QUEUED",
                        "billing_bucket": "NONE",
                        "billing_amount": 0,
                        "deletion_requested_at": None,
                        "deleted_at": None,
                        "created_at": datetime.now(timezone.utc),
                        "finished_at": None,
                    }
                    db.tasks[tid] = row
                    return _Cur(row=dict(row))
                if s.startswith("UPDATE tasks SET billing_bucket=%s"):
                    b, a, tid = params
                    db.tasks[tid]["billing_bucket"] = b
                    db.tasks[tid]["billing_amount"] = a
                    return _Cur()
                if s.startswith("SELECT id, role, password_hash FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE"):
                    u = db.users.get(params[0])
                    if u and u["disabled_at"] is None:
                        return _Cur(row={"id": u["id"], "role": u["role"], "password_hash": u["password_hash"]})
                    return _Cur(row=None)
                if s.startswith("SELECT count(*) AS n FROM tasks WHERE user_id = %s AND status = 'QUEUED'"):
                    uid = params[0]
                    n = sum(
                        1 for t in db.tasks.values()
                        if t["user_id"] == uid and t["status"] == "QUEUED" and t.get("deletion_requested_at") is None and t.get("deleted_at") is None
                    )
                    return _Cur(row={"n": n})
                if s.startswith("SELECT 1 FROM tasks"):
                    return _Cur(row=None)
                if s.startswith("SELECT * FROM tasks WHERE id=%s AND user_id=%s FOR UPDATE"):
                    t = db.tasks.get(params[0])
                    return _Cur(row=dict(t) if t and t["user_id"] == params[1] else None)
                if s.startswith("SELECT id, user_id FROM tasks WHERE created_at <= %s"):
                    return _Cur(rows=[])
                if s.startswith("UPDATE tasks t SET deleted_at = %s") or s.startswith("DELETE FROM tasks WHERE deleted_at"):
                    return _Cur()
                if s.startswith("SELECT storage_key FROM pending_object_deletes"):
                    skip = set(params[0]) if params else set()
                    return _Cur(rows=[{"storage_key": k} for k in sorted(db.pending_deletes) if k not in skip])
                if s.startswith("INSERT INTO pending_object_deletes"):
                    db.pending_deletes.add(params[0])
                    return _Cur()
                if s.startswith("DELETE FROM pending_object_deletes"):
                    db.pending_deletes.discard(params[0])
                    return _Cur()
                if s.startswith("UPDATE credit_ledger SET task_id = NULL, user_id = NULL"):
                    for entry in db.ledger.values():
                        if entry.get("user_id") == params[0]:
                            entry["task_id"] = None
                            entry["user_id"] = None
                    return _Cur()
                if s.startswith("INSERT INTO credit_ledger"):
                    uid, tid, ek, et, bucket, meta = params
                    db.ledger[ek] = {"id": uuid4(), "user_id": uid, "task_id": tid, "event_type": et, "bucket": bucket}
                    return _Cur(row={"id": db.ledger[ek]["id"]})
                if s.startswith("INSERT INTO media_assets"):
                    tid, uid, key, bsize, has_audio = params
                    aid = uuid4()
                    db.assets[aid] = {
                        "id": aid,
                        "task_id": tid,
                        "user_id": uid,
                        "asset_kind": "ORIGINAL",
                        "storage_key": key,
                        "byte_size": bsize,
                        "has_audio": has_audio,
                        "cleanup_state": "REGISTERED",
                        "deleted_at": None,
                    }
                    return _Cur()
                if s.startswith("SELECT storage_key FROM media_assets WHERE user_id=%s AND cleanup_state<>'DELETED'"):
                    return _Cur(rows=[
                        {"storage_key": a["storage_key"]}
                        for a in db.assets.values()
                        if a["user_id"] == params[0] and a["cleanup_state"] != "DELETED"
                    ])
                if s.startswith("SELECT a.id, a.task_id, a.user_id, a.storage_key FROM media_assets a JOIN tasks t ON t.id = a.task_id WHERE a.cleanup_state IN ('REGISTERED', 'FAILED')"):
                    cutoff = params[0]
                    rows = []
                    for a in db.assets.values():
                        t = db.tasks.get(a["task_id"])
                        if (
                            a["cleanup_state"] in ("REGISTERED", "FAILED")
                            and t
                            and t["deletion_requested_at"] is None
                            and t["status"] in ("SUCCEEDED", "FAILED", "CANCELLED")
                            and (t["finished_at"] or t["created_at"]) <= cutoff
                        ):
                            rows.append({"id": a["id"], "task_id": a["task_id"], "user_id": a["user_id"], "storage_key": a["storage_key"]})
                    return _Cur(rows=rows)
                if s.startswith("SELECT id, status, deletion_requested_at, finished_at, created_at FROM tasks WHERE id = %s AND user_id = %s FOR UPDATE"):
                    t = db.tasks.get(params[0])
                    if t and t["user_id"] == params[1]:
                        return _Cur(row=dict(t))
                    return _Cur(row=None)
                if s.startswith("SELECT id, storage_key, cleanup_state FROM media_assets WHERE id = %s AND cleanup_state IN ('REGISTERED', 'FAILED') FOR UPDATE"):
                    a = db.assets.get(params[0])
                    if a and a["cleanup_state"] in ("REGISTERED", "FAILED"):
                        return _Cur(row=dict(a))
                    return _Cur(row=None)
                if s.startswith("UPDATE media_assets SET cleanup_state = 'FAILED' WHERE id = %s"):
                    db.assets[params[0]]["cleanup_state"] = "FAILED"
                    return _Cur()
                if s.startswith("SELECT a.id, a.task_id, a.storage_key FROM media_assets a JOIN tasks t ON t.id = a.task_id WHERE t.deletion_requested_at IS NOT NULL"):
                    assert "ORDER BY (a.cleanup_state = 'FAILED') ASC" in s
                    return _Cur(rows=[])
                if s.startswith("UPDATE media_assets SET cleanup_state='DELETED'"):
                    now, aid = params
                    db.assets[aid]["cleanup_state"] = "DELETED"
                    db.assets[aid]["deleted_at"] = now
                    return _Cur()
                if s.startswith("SELECT 1 FROM media_assets WHERE task_id = %s AND asset_kind = 'ORIGINAL' AND cleanup_state = 'REGISTERED'"):
                    found = any(
                        a["task_id"] == params[0] and a["asset_kind"] == "ORIGINAL" and a["cleanup_state"] == "REGISTERED"
                        for a in db.assets.values()
                    )
                    return _Cur(row={"?column?": 1} if found else None)
                raise AssertionError(f"Unexpected SQL: {s}")

        @contextmanager
        def _ctx():
            snapshot = copy.deepcopy((db.users, db.intents, db.tasks, db.assets, db.ledger, db.results, db.limits, db.pending_deletes))
            try:
                yield _Conn()
            except BaseException:
                db.users, db.intents, db.tasks, db.assets, db.ledger, db.results, db.limits, db.pending_deletes = snapshot
                raise

        return _ctx()


def test_presign_validation_and_pending_cap(monkeypatch):
    db = _FakeUploadDB()
    u = db.add_user()
    monkeypatch.setenv("PRESIGNED_UPLOAD_ENABLED", "true")
    monkeypatch.setenv("MEDIA_MAX_BYTES", "10000")
    config.reset_settings_cache()
    signed_lengths: list[int | None] = []
    monkeypatch.setattr(ingest_service.database, "connect", db.connect)
    monkeypatch.setattr(
        ingest_service.storage,
        "generate_presigned_put_url",
        lambda k, content_type, expires_seconds, content_length=None: (signed_lengths.append(content_length) or f"https://s3/{k}"),
    )

    # Unsupported extension
    with pytest.raises(errors.InputError) as exc:
        ingest_service.create_presigned_upload(u["id"], filename="notes.pdf", declared_bytes=100)
    assert exc.value.code == "UNSUPPORTED_FORMAT"

    # Oversize declared_bytes
    with pytest.raises(errors.InputError) as exc:
        ingest_service.create_presigned_upload(u["id"], filename="clip.mp4", declared_bytes=10001)
    assert exc.value.code == "FILE_TOO_LARGE"
    assert exc.value.status == 413

    # Create max pending intents for paid user (5) — untrusted content_type always ignored & content_length signed
    u_paid = db.add_user(paid_credits=2)
    for idx in range(ingest_service.MAX_PENDING_UPLOAD_INTENTS_PAID):
        res = ingest_service.create_presigned_upload(u_paid["id"], filename=f"clip{idx}.mp4", declared_bytes=500, content_type="video/evil")
        assert res["method"] == "PUT"
        assert res["headers"]["Content-Type"] == "video/mp4"
    assert signed_lengths == [500] * ingest_service.MAX_PENDING_UPLOAD_INTENTS_PAID

    # 6th pending intent for paid user hits TOO_MANY_PENDING_UPLOADS
    with pytest.raises(errors.RateLimitError) as exc:
        ingest_service.create_presigned_upload(u_paid["id"], filename="extra.mp4", declared_bytes=500)
    assert exc.value.code == "TOO_MANY_PENDING_UPLOADS"

    # Trial-only user hits stricter cap (2 pending intents)
    for idx in range(ingest_service.MAX_PENDING_UPLOAD_INTENTS_TRIAL):
        ingest_service.create_presigned_upload(u["id"], filename=f"t{idx}.mp4", declared_bytes=500)
    with pytest.raises(errors.RateLimitError) as exc_t:
        ingest_service.create_presigned_upload(u["id"], filename="t_extra.mp4", declared_bytes=500)
    assert exc_t.value.code == "TOO_MANY_PENDING_UPLOADS"

    # Rate limit check (10/min actor)
    u_rl = db.add_user(paid_credits=2)
    monkeypatch.setattr(ingest_service, "MAX_PENDING_UPLOAD_INTENTS_PAID", 20)
    for idx in range(ingest_service.PRESIGN_ACTOR_LIMIT_PER_MIN):
        ingest_service.create_presigned_upload(u_rl["id"], filename=f"r{idx}.mp4", declared_bytes=100, source_ip="10.9.0.1")
    with pytest.raises(errors.RateLimitError) as exc_rl:
        ingest_service.create_presigned_upload(u_rl["id"], filename="r_over.mp4", declared_bytes=100, source_ip="10.9.0.1")
    assert exc_rl.value.code == "RATE_LIMITED"
    monkeypatch.setattr(ingest_service, "MAX_PENDING_UPLOAD_INTENTS_PAID", 5)

    # Disabled switch rejected
    monkeypatch.setenv("PRESIGNED_UPLOAD_ENABLED", "false")
    config.reset_settings_cache()
    with pytest.raises(errors.AppError) as exc:
        ingest_service.create_presigned_upload(u["id"], filename="clip.mp4", declared_bytes=500)
    assert exc.value.code == "PRESIGNED_UPLOAD_DISABLED"
    assert exc.value.status == 403

    # Unverified user without personal video provider blocked with 403 EMAIL_NOT_VERIFIED
    monkeypatch.setenv("PRESIGNED_UPLOAD_ENABLED", "true")
    config.reset_settings_cache()
    u_unv = db.add_user(trial_credits=0, paid_credits=0, verified=False)
    with pytest.raises(errors.AppError) as exc_unv:
        ingest_service.create_presigned_upload(u_unv["id"], filename="u.mp4", declared_bytes=500)
    assert exc_unv.value.code == "EMAIL_NOT_VERIFIED"
    assert exc_unv.value.status == 403

    # Trial-only upload size cap
    u_trial = db.add_user(trial_credits=1, paid_credits=0)
    monkeypatch.setenv("TRIAL_MAX_UPLOAD_BYTES", "2000")
    config.reset_settings_cache()
    with pytest.raises(errors.InputError) as exc_sz:
        ingest_service.create_presigned_upload(u_trial["id"], filename="big.mp4", declared_bytes=2001)
    assert exc_sz.value.code == "TRIAL_FILE_TOO_LARGE"
    assert exc_sz.value.status == 413
    assert "MB" in exc_sz.value.detail
    assert "API Key" not in exc_sz.value.detail
    config.reset_settings_cache()


def test_complete_presigned_upload_lifecycle_and_safety(monkeypatch):
    db = _FakeUploadDB()
    u1 = db.add_user(trial_credits=1)
    u2 = db.add_user(trial_credits=0)
    deleted: list[str] = []
    monkeypatch.setenv("PRESIGNED_UPLOAD_ENABLED", "true")
    monkeypatch.setenv("MEDIA_MAX_BYTES", "10000")
    config.reset_settings_cache()
    monkeypatch.setattr(ingest_service.database, "connect", db.connect)
    monkeypatch.setattr(ingest_service.storage, "generate_presigned_put_url", lambda k, content_type, expires_seconds, content_length=None: f"https://s3/{k}")
    monkeypatch.setattr(ingest_service.storage, "delete_object", lambda key: deleted.append(key) or True)
    monkeypatch.setattr(ingest_service.storage, "download_file", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("API must not download uploaded file")))
    monkeypatch.setattr(
        ingest_service.model_provider_service,
        "validate_user_model_choice",
        lambda _conn, _uid, _role, cat, _m, _p, optional=False, allow_global_default=True: (("m", uuid4()) if cat == "video" else (None, None)),
    )
    monkeypatch.setattr(ingest_service.quota_service, "uses_global_provider", lambda _c, _mp, _ap: True)

    p1 = ingest_service.create_presigned_upload(u1["id"], filename="ok.mp4", declared_bytes=500)
    id1 = uuid4().__class__(p1["intent_id"])

    # Wrong owner -> 404
    with pytest.raises(errors.NotFoundError):
        ingest_service.complete_presigned_upload(u2["id"], id1)

    # Oversize actual object -> ABORTED + S3 deleted
    p_big = ingest_service.create_presigned_upload(u1["id"], filename="big.mp4", declared_bytes=500)
    id_big = uuid4().__class__(p_big["intent_id"])
    monkeypatch.setattr(ingest_service.storage, "object_metadata", lambda _k: {"ContentLength": 99999})
    with pytest.raises(errors.InputError) as exc:
        ingest_service.complete_presigned_upload(u1["id"], id_big)
    assert exc.value.code == "FILE_TOO_LARGE"
    assert db.intents[id_big]["status"] == "ABORTED"
    assert db.intents[id_big]["storage_key"] in deleted

    # Size mismatch (actual != declared) -> ABORTED + S3 deleted
    p_mis = ingest_service.create_presigned_upload(u1["id"], filename="mis.mp4", declared_bytes=500)
    id_mis = uuid4().__class__(p_mis["intent_id"])
    monkeypatch.setattr(ingest_service.storage, "object_metadata", lambda _k: {"ContentLength": 499})
    with pytest.raises(errors.InputError) as exc:
        ingest_service.complete_presigned_upload(u1["id"], id_mis)
    assert exc.value.code == "SIZE_MISMATCH"
    assert db.intents[id_mis]["status"] == "ABORTED"
    assert db.intents[id_mis]["storage_key"] in deleted

    # Expired intent -> EXPIRED + S3 deleted + 410
    p_exp = ingest_service.create_presigned_upload(u1["id"], filename="exp.mp4", declared_bytes=500)
    id_exp = uuid4().__class__(p_exp["intent_id"])
    db.intents[id_exp]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=5)
    with pytest.raises(errors.AppError) as exc:
        ingest_service.complete_presigned_upload(u1["id"], id_exp)
    assert exc.value.code == "UPLOAD_INTENT_EXPIRED" and exc.value.status == 410
    assert db.intents[id_exp]["status"] == "EXPIRED"
    assert db.intents[id_exp]["storage_key"] in deleted

    # Billing failure (insufficient credits) -> rolls back cleanly, keeps intent PENDING & S3 intact for retry!
    monkeypatch.setattr(ingest_service.storage, "object_metadata", lambda _k: {"ContentLength": 500})
    p_nocred = ingest_service.create_presigned_upload(u2["id"], filename="nocred.mp4", declared_bytes=500)
    id_nocred = uuid4().__class__(p_nocred["intent_id"])
    with pytest.raises(errors.AppError) as exc:
        ingest_service.complete_presigned_upload(u2["id"], id_nocred)
    assert exc.value.code == "INSUFFICIENT_CREDITS"
    assert db.intents[id_nocred]["status"] == "PENDING"
    assert db.intents[id_nocred]["storage_key"] not in deleted

    # Failed S3 delete during abort leaves ABORTED with object_deleted_at=None so cleanup retries it
    p_faildel = ingest_service.create_presigned_upload(u1["id"], filename="faildel.mp4", declared_bytes=500)
    id_faildel = uuid4().__class__(p_faildel["intent_id"])
    monkeypatch.setattr(ingest_service.storage, "object_metadata", lambda _k: {"ContentLength": 499})
    monkeypatch.setattr(ingest_service.storage, "delete_object", lambda _k: False)
    with pytest.raises(errors.InputError) as exc_fd:
        ingest_service.complete_presigned_upload(u1["id"], id_faildel)
    assert exc_fd.value.code == "SIZE_MISMATCH"
    assert db.intents[id_faildel]["status"] == "ABORTED"
    assert db.intents[id_faildel]["object_deleted_at"] is None

    # S3 ClientError during object_metadata returns 503 STORAGE_UNAVAILABLE
    monkeypatch.setattr(
        ingest_service.storage,
        "object_metadata",
        lambda _k: (_ for _ in ()).throw(ClientError({"Error": {"Code": "500"}}, "HeadObject")),
    )
    with pytest.raises(errors.AppError) as exc_s3:
        ingest_service.complete_presigned_upload(u1["id"], id1)
    assert exc_s3.value.code == "STORAGE_UNAVAILABLE"
    assert exc_s3.value.status == 503
    monkeypatch.setattr(ingest_service.storage, "object_metadata", lambda _k: {"ContentLength": 500})
    monkeypatch.setattr(ingest_service.storage, "delete_object", lambda key: deleted.append(key) or True)

    # Recent repeated TRIAL USER_INPUT failures block completion with 429 TRIAL_RATE_LIMITED
    for _ in range(3):
        tid = uuid4()
        db.tasks[tid] = {
            "id": tid,
            "user_id": u1["id"],
            "billing_bucket": "TRIAL",
            "status": "FAILED",
            "failure_category": "USER_INPUT",
            "finished_at": datetime.now(timezone.utc) - timedelta(minutes=1),
        }
    with pytest.raises(errors.RateLimitError) as exc_trl:
        ingest_service.complete_presigned_upload(u1["id"], id1)
    assert exc_trl.value.code == "TRIAL_RATE_LIMITED"
    db.tasks.clear()

    # Happy path -> COMPLETED, task queued with duration_seconds=None, trial credit charged, replay rejected 409
    done = ingest_service.complete_presigned_upload(u1["id"], id1)
    assert done["billing_bucket"] == "TRIAL"
    assert done["duration_seconds"] is None
    assert done["has_audio"] is None
    assert db.intents[id1]["status"] == "COMPLETED"
    assert db.users[u1["id"]]["trial_credits"] == 0
    with pytest.raises(errors.ConflictError) as exc:
        ingest_service.complete_presigned_upload(u1["id"], id1)
    assert exc.value.code == "UPLOAD_INTENT_ALREADY_USED"
    config.reset_settings_cache()


def test_legacy_upload_disabled_returns_403(monkeypatch):
    monkeypatch.setenv("LEGACY_DIRECT_UPLOAD_ENABLED", "false")
    config.reset_settings_cache()
    app = create_app()
    principal = auth_service.Principal(
        id=uuid4(), email="u@example.com", username="u", role="USER",
        theme_preference="system", language_preference="zh", session_id=uuid4(),
    )
    app.dependency_overrides[auth_service.mutation_user] = lambda: principal
    client = TestClient(app)
    resp = client.post("/inputs/upload", content=b"123")
    assert resp.status_code == 403
    assert resp.json()["code"] == "LEGACY_UPLOAD_DISABLED"
    config.reset_settings_cache()


def test_cleanup_expired_intents_media_retention_and_retry_block(monkeypatch):
    db = _FakeUploadDB()
    u = db.add_user(trial_credits=1)
    deleted: list[str] = []
    monkeypatch.setenv("MEDIA_RETENTION_HOURS", "24")
    config.reset_settings_cache()
    monkeypatch.setattr(cleanup_service.database, "connect", db.connect)
    monkeypatch.setattr(cleanup_service.storage, "delete_object", lambda k: deleted.append(k) or True)
    monkeypatch.setattr(task_service.database, "connect", db.connect)

    # Expired pending upload intent
    iid = uuid4()
    db.intents[iid] = {
        "id": iid,
        "user_id": u["id"],
        "storage_key": "uploads/u/stale.mp4",
        "filename": "stale.mp4",
        "content_type": "video/mp4",
        "declared_bytes": 100,
        "max_bytes": 1000,
        "status": "PENDING",
        "expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
    }
    # Terminal task past 24h retention with task_result preserved
    tid = uuid4()
    db.tasks[tid] = {
        "id": tid,
        "user_id": u["id"],
        "source_type": "LOCAL",
        "status": "FAILED",
        "retry_count": 0,
        "cooldown_until": None,
        "deletion_requested_at": None,
        "deleted_at": None,
        "created_at": datetime.now(timezone.utc) - timedelta(hours=30),
        "finished_at": datetime.now(timezone.utc) - timedelta(hours=25),
    }
    aid = uuid4()
    db.assets[aid] = {
        "id": aid,
        "task_id": tid,
        "user_id": u["id"],
        "asset_kind": "ORIGINAL",
        "storage_key": "originals/u/old.mp4",
        "cleanup_state": "REGISTERED",
        "deleted_at": None,
    }
    aid_failed = uuid4()
    db.assets[aid_failed] = {
        "id": aid_failed,
        "task_id": tid,
        "user_id": u["id"],
        "asset_kind": "ORIGINAL",
        "storage_key": "originals/u/retry-failed.mp4",
        "cleanup_state": "FAILED",
        "deleted_at": None,
    }
    db.results[tid] = {"markdown": "# kept summary"}

    cleaned = cleanup_service.run_cleanup_pass()
    assert cleaned == 3
    assert db.intents[iid]["status"] == "EXPIRED"
    assert db.assets[aid]["cleanup_state"] == "DELETED"
    assert db.assets[aid_failed]["cleanup_state"] == "DELETED"
    assert "uploads/u/stale.mp4" in deleted
    assert "originals/u/old.mp4" in deleted
    assert "originals/u/retry-failed.mp4" in deleted
    assert tid in db.results  # summary preserved!
    assert set(db.deleted_ttls) == {"email_verification_codes", "sessions", "auth_limits", "upload_intents"}

    # Retrying local task after media cleanup fails with MEDIA_EXPIRED
    with pytest.raises(errors.ConflictError) as exc:
        task_service.request_retry(tid, u["id"])
    assert exc.value.code == "MEDIA_EXPIRED"
    config.reset_settings_cache()


def test_delete_account_cleans_pending_upload_intents(monkeypatch):
    monkeypatch.setenv("S3_BUCKET", "test-bucket")
    config.reset_settings_cache()
    db = _FakeUploadDB()
    u = db.add_user()
    iid = uuid4()
    db.intents[iid] = {
        "id": iid,
        "user_id": u["id"],
        "storage_key": "uploads/u/pending.mp4",
        "filename": "pending.mp4",
        "content_type": "video/mp4",
        "declared_bytes": 100,
        "max_bytes": 1000,
        "status": "PENDING",
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=15),
        "object_deleted_at": None,
    }
    iid_orphan = uuid4()
    db.intents[iid_orphan] = {
        "id": iid_orphan,
        "user_id": u["id"],
        "storage_key": "uploads/u/aborted-orphan.mp4",
        "filename": "aborted.mp4",
        "content_type": "video/mp4",
        "declared_bytes": 100,
        "max_bytes": 1000,
        "status": "ABORTED",
        "expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
        "object_deleted_at": None,
    }
    iid_done = uuid4()
    db.intents[iid_done] = {
        "id": iid_done,
        "user_id": u["id"],
        "storage_key": "uploads/u/already-deleted.mp4",
        "filename": "done.mp4",
        "content_type": "video/mp4",
        "declared_bytes": 100,
        "max_bytes": 1000,
        "status": "EXPIRED",
        "expires_at": datetime.now(timezone.utc) - timedelta(minutes=10),
        "object_deleted_at": datetime.now(timezone.utc) - timedelta(minutes=9),
    }
    db.ledger["spend:t1"] = {"id": uuid4(), "user_id": u["id"], "task_id": uuid4(), "event_type": "SPEND_TRIAL", "bucket": "TRIAL"}
    deleted: list[str] = []
    in_db = {"active": False}
    locks_seen: list[int] = []
    orig_connect = db.connect

    @contextmanager
    def tracking_connect(bounded=True):
        in_db["active"] = True
        try:
            with orig_connect(bounded=bounded) as conn:
                orig_exec = conn.execute

                def wrapped_exec(sql, params=()):
                    if "pg_advisory_xact_lock" in sql:
                        locks_seen.append(params[0])
                        return _Cur()
                    return orig_exec(sql, params)

                conn.execute = wrapped_exec
                yield conn
        finally:
            in_db["active"] = False

    def _delete_outside_tx(k):
        assert in_db["active"] is False, "S3 delete must NOT run while DB connection/lock is held"
        assert u["id"] not in db.users, "User row must be deleted before post-commit S3 cleanup"
        deleted.append(k)
        return k != "uploads/u/aborted-orphan.mp4"  # simulate transient failure on one object

    monkeypatch.setattr(account_service.database, "connect", tracking_connect)
    monkeypatch.setattr(account_service.storage, "delete_object", _delete_outside_tx)
    monkeypatch.setattr(account_service, "_verify_current_password", lambda *_a: db.users[u["id"]])

    principal = auth_service.Principal(
        id=u["id"], email=u["email_normalized"], username="u", role="USER",
        theme_preference="system", language_preference="zh", session_id=uuid4(),
    )
    account_service.delete_account(principal, "Pass!1234", SimpleNamespace(headers={}, cookies={}), Response())
    assert locks_seen == [account_service.ADMIN_MUTATION_LOCK_ID]
    assert set(deleted) == {"uploads/u/pending.mp4", "uploads/u/aborted-orphan.mp4"}
    assert db.pending_deletes == {"uploads/u/aborted-orphan.mp4"}  # failed key stays in outbox for retry!
    assert db.ledger["spend:t1"]["user_id"] is None and db.ledger["spend:t1"]["task_id"] is None
    assert u["id"] not in db.users

    # cleanup_service drains remaining pending_object_deletes row on retry
    cleanup_service.reset_intent_backoff()
    monkeypatch.setattr(cleanup_service.database, "connect", db.connect)
    monkeypatch.setattr(cleanup_service.storage, "delete_object", lambda _k: True)
    assert cleanup_service.run_cleanup_pass() == 1
    assert db.pending_deletes == set()
    config.reset_settings_cache()


def test_delete_account_guards_queued_task(monkeypatch):
    db = _FakeUploadDB()
    u = db.add_user()
    tid = uuid4()
    db.tasks[tid] = {"id": tid, "user_id": u["id"], "status": "QUEUED"}
    orig_connect = db.connect

    @contextmanager
    def queued_connect(bounded=True):
        with orig_connect(bounded=bounded) as conn:
            orig_exec = conn.execute

            def wrapped_exec(sql, params=()):
                s = " ".join(sql.split())
                if s.startswith("SELECT 1 FROM tasks WHERE user_id=%s AND status IN ('QUEUED', 'PROCESSING')"):
                    found = any(t["user_id"] == params[0] and t["status"] in ("QUEUED", "PROCESSING") for t in db.tasks.values())
                    return _Cur(row={"?column?": 1} if found else None)
                return orig_exec(sql, params)

            conn.execute = wrapped_exec
            yield conn

    monkeypatch.setattr(account_service.database, "connect", queued_connect)
    monkeypatch.setattr(account_service, "_verify_current_password", lambda *_a: db.users[u["id"]])
    p = auth_service.Principal(id=u["id"], email=u["email_normalized"], username="u", role="USER", theme_preference="system", language_preference="zh", session_id=uuid4())
    with pytest.raises(errors.ConflictError) as exc_q:
        account_service.delete_account(p, "Pass!1234", SimpleNamespace(headers={}, cookies={}), Response())
    assert exc_q.value.code == "ACTIVE_TASKS_EXIST"


def test_worker_idle_poll_seconds_used(monkeypatch):
    monkeypatch.setenv("WORKER_POLL_SECONDS", "0.2")
    monkeypatch.setenv("WORKER_IDLE_POLL_SECONDS", "3.5")
    config.reset_settings_cache()
    waits: list[float] = []

    class _StopEvent:
        def __init__(self):
            self._stopped = False

        def is_set(self):
            return self._stopped

        def wait(self, timeout):
            waits.append(timeout)
            self._stopped = True
            return True

    monkeypatch.setattr(worker_runner.task_queue, "claim_next", lambda _slot: None)
    worker_runner._run_slot("slot-0", _StopEvent(), lambda _ctx: None)
    assert waits == [3.5]
    config.reset_settings_cache()


def test_worker_local_probe_input_error_fails_as_user_input(monkeypatch, tmp_path):
    monkeypatch.setenv("WORK_DIR", str(tmp_path))
    config.reset_settings_cache()
    failed: list[tuple[str, str]] = []
    monkeypatch.setattr(worker_pipeline.storage, "download_file", lambda _k, p, max_bytes, checkpoint=None: p.write_bytes(b"corrupt") or 7)
    monkeypatch.setattr(
        worker_pipeline,
        "probe_media",
        lambda _p, filename=None: (_ for _ in ()).throw(errors.InputError("INVALID_MEDIA", "corrupt", 422)),
    )
    monkeypatch.setattr(
        worker_pipeline,
        "_load_attempt_context",
        lambda ctx: (
            {"id": ctx.id, "user_id": uuid4(), "source_type": "LOCAL", "display_filename": "bad.mp4", "evidence_mode": "AUDIO_ONLY"},
            {"storage_key": "uploads/u/bad.mp4", "has_audio": None},
        ),
    )
    ctx = SimpleNamespace(
        id=uuid4(),
        generation=1,
        cancelled=SimpleNamespace(is_set=lambda: False),
        checkpoint=lambda: True,
        set_stage=lambda _s: None,
        fenced_write=lambda fn: None,
        fail=lambda cat, code: failed.append((cat, code)),
    )
    with pytest.raises(errors.InputError):
        worker_pipeline.execute_task(ctx, adapter=None)
    assert failed == [("USER_INPUT", "INVALID_MEDIA")]
    config.reset_settings_cache()


def test_migrations_ready_and_cleanup_stale_work_dirs(monkeypatch, tmp_path):
    # migrations_ready
    mig_dir = tmp_path / "migs"
    mig_dir.mkdir()
    f1 = mig_dir / "001_test.sql"
    f1.write_text("SELECT 1;\n", encoding="utf-8")
    digest = hashlib.sha256(f1.read_bytes()).hexdigest()

    class _Conn:
        def __init__(self, rows):
            self._rows = rows

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def execute(self, _sql):
            return _Cur(rows=self._rows)

    monkeypatch.setattr(migrations.psycopg, "connect", lambda *_a, **_kw: _Conn([("001_test.sql", digest)]))
    migrations.reset_migrations_ready_cache()
    assert migrations.migrations_ready("postgresql://u:p@localhost:5432/db", directory=mig_dir, cache_ttl_seconds=30.0) is True
    # Cached hit does not re-query DB even if connection would fail
    monkeypatch.setattr(migrations.psycopg, "connect", lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should use cache")))
    assert migrations.migrations_ready("postgresql://u:p@localhost:5432/db", directory=mig_dir, cache_ttl_seconds=30.0) is True
    migrations.reset_migrations_ready_cache()
    monkeypatch.setattr(migrations.psycopg, "connect", lambda *_a, **_kw: _Conn([("001_test.sql", "wrong")]))
    assert migrations.migrations_ready("postgresql://u:p@localhost:5432/db", directory=mig_dir, cache_ttl_seconds=0.0) is False
    monkeypatch.setattr(migrations.psycopg, "connect", lambda *_a, **_kw: _Conn([]))
    assert migrations.migrations_ready("postgresql://u:p@localhost:5432/db", directory=mig_dir, cache_ttl_seconds=0.0) is False

    # /health/ready uses single pooled database.connect() call
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    config.reset_settings_cache()
    connect_calls = 0

    @contextmanager
    def fake_pool_connect(bounded=True):
        nonlocal connect_calls
        connect_calls += 1
        yield _Conn([("001_test.sql", digest)])

    monkeypatch.setattr(health_api.database, "connect", fake_pool_connect)
    monkeypatch.setattr(health_api.migrations, "migrations_ready", lambda connection=None: connection is not None)
    monkeypatch.setattr(health_api.storage, "object_store_ready", lambda: True)
    assert health_api.ready() == {"status": "ready"}
    assert connect_calls == 1
    config.reset_settings_cache()

    # cleanup_stale_work_dirs
    work = tmp_path / "work"
    work.mkdir()
    old_dir = work / "upload-old"
    old_dir.mkdir()
    fresh_dir = work / "task-fresh"
    fresh_dir.mkdir()
    other_dir = work / "keep-me"
    other_dir.mkdir()
    old_ts = datetime.now(timezone.utc).timestamp() - 7200
    os.utime(old_dir, (old_ts, old_ts))
    os.utime(other_dir, (old_ts, old_ts))
    assert cleanup_service.cleanup_stale_work_dirs(work, max_age_seconds=3600) == 1
    assert not old_dir.exists()
    assert fresh_dir.exists()
    assert other_dir.exists()


def test_cleanup_intent_backoff_and_media_race_guard(monkeypatch):
    cleanup_service.reset_intent_backoff()
    db = _FakeUploadDB()
    u = db.add_user()
    monkeypatch.setattr(cleanup_service.database, "connect", db.connect)

    # 1. Expired intent backoff prevents failing older intent from starving newer one, and ABORTED w/ object_deleted_at=NULL is retried.
    iid_bad = uuid4()
    iid_good = uuid4()
    iid_aborted = uuid4()
    db.intents[iid_bad] = {
        "id": iid_bad, "user_id": u["id"], "storage_key": "uploads/u/bad.mp4",
        "filename": "bad.mp4", "content_type": "video/mp4", "declared_bytes": 10, "max_bytes": 100,
        "status": "PENDING", "expires_at": datetime.now(timezone.utc) - timedelta(hours=2),
        "object_deleted_at": None,
    }
    db.intents[iid_good] = {
        "id": iid_good, "user_id": u["id"], "storage_key": "uploads/u/good.mp4",
        "filename": "good.mp4", "content_type": "video/mp4", "declared_bytes": 10, "max_bytes": 100,
        "status": "PENDING", "expires_at": datetime.now(timezone.utc) - timedelta(minutes=5),
        "object_deleted_at": None,
    }
    db.intents[iid_aborted] = {
        "id": iid_aborted, "user_id": u["id"], "storage_key": "uploads/u/aborted.mp4",
        "filename": "aborted.mp4", "content_type": "video/mp4", "declared_bytes": 10, "max_bytes": 100,
        "status": "ABORTED", "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10),
        "object_deleted_at": None,
    }
    calls: list[str] = []
    monkeypatch.setattr(cleanup_service.storage, "delete_object", lambda k: (calls.append(k), k != "uploads/u/bad.mp4")[1])
    assert cleanup_service.run_cleanup_pass() == 2
    assert db.intents[iid_bad]["status"] == "EXPIRED"
    assert db.intents[iid_bad]["object_deleted_at"] is None
    assert db.intents[iid_good]["status"] == "EXPIRED"
    assert db.intents[iid_good]["object_deleted_at"] is not None
    assert db.intents[iid_aborted]["object_deleted_at"] is not None
    # Second pass skips backed-off iid_bad!
    calls.clear()
    assert cleanup_service.run_cleanup_pass() == 0
    assert calls == []
    cleanup_service.reset_intent_backoff()

    # 2. Media retention flips REGISTERED -> FAILED before S3 delete and skips task retried to QUEUED.
    tid_raced = uuid4()
    tid_ok = uuid4()
    old = datetime.now(timezone.utc) - timedelta(hours=30)
    db.tasks[tid_raced] = {"id": tid_raced, "user_id": u["id"], "source_type": "LOCAL", "status": "QUEUED", "deletion_requested_at": None, "deleted_at": None, "created_at": old, "finished_at": old}
    db.tasks[tid_ok] = {"id": tid_ok, "user_id": u["id"], "source_type": "LOCAL", "status": "SUCCEEDED", "deletion_requested_at": None, "deleted_at": None, "created_at": old, "finished_at": old}
    aid_raced = uuid4()
    aid_ok = uuid4()
    db.assets[aid_raced] = {"id": aid_raced, "task_id": tid_raced, "user_id": u["id"], "asset_kind": "ORIGINAL", "storage_key": "originals/u/raced.mp4", "cleanup_state": "REGISTERED", "deleted_at": None}
    db.assets[aid_ok] = {"id": aid_ok, "task_id": tid_ok, "user_id": u["id"], "asset_kind": "ORIGINAL", "storage_key": "originals/u/ok.mp4", "cleanup_state": "REGISTERED", "deleted_at": None}
    seen_state_during_delete: dict[str, str] = {}

    def _delete_check(key):
        if key == "originals/u/ok.mp4":
            seen_state_during_delete[key] = db.assets[aid_ok]["cleanup_state"]
        return True

    monkeypatch.setattr(cleanup_service.storage, "delete_object", _delete_check)
    cleanup_service.run_cleanup_pass()
    assert seen_state_during_delete["originals/u/ok.mp4"] == "FAILED"
    assert db.assets[aid_ok]["cleanup_state"] == "DELETED"
    assert db.assets[aid_raced]["cleanup_state"] == "REGISTERED"


def test_database_pool_health_and_keepalive_options(monkeypatch):
    captured = {}

    class _FakePool:
        closed = False

        def __init__(self, **kwargs):
            captured.update(kwargs)

        def close(self):
            self.closed = True

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    config.reset_settings_cache()
    monkeypatch.setattr(database, "ConnectionPool", _FakePool)
    monkeypatch.setattr(database.ConnectionPool, "check_connection", staticmethod(lambda _c: None), raising=False)
    try:
        database.close_pool()
        database.get_pool()
        assert captured["max_idle"] == 300
        assert captured["max_lifetime"] == 1800
        assert "check" in captured
        assert captured["kwargs"]["connect_timeout"] == 5
        assert captured["kwargs"]["keepalives"] == 1
        assert captured["kwargs"]["keepalives_idle"] == 30
        assert captured["kwargs"]["keepalives_interval"] == 10
        assert captured["kwargs"]["keepalives_count"] == 3
    finally:
        database.close_pool()
        config.reset_settings_cache()
