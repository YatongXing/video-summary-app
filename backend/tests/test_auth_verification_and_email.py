"""Unit tests for Turnstile, email adapters, email verification, and password reset."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import logging
import re
from types import SimpleNamespace
from uuid import uuid4

from fastapi import BackgroundTasks, Response
from fastapi.testclient import TestClient
import httpx
import pytest

from app.core import config, errors, security
from app.main import create_app
from app.services import account_service, auth_service, email_service, turnstile_service


def _make_request(host: str = "127.0.0.1", origin: str | None = None, cookies: dict | None = None, headers: dict | None = None):
    hdrs = dict(headers or {})
    if origin is not None:
        hdrs["origin"] = origin
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers=hdrs,
        cookies=dict(cookies or {}),
    )


class _FakeCur:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows if rows is not None else ([] if row is None else [row])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


# ---------------------------------------------------------------------------
# Turnstile tests
# ---------------------------------------------------------------------------


def test_turnstile_disabled_is_noop(monkeypatch):
    monkeypatch.setenv("TURNSTILE_ENABLED", "false")
    config.reset_settings_cache()
    called = False

    def fake_post(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("httpx.post must not be called when disabled")

    monkeypatch.setattr(turnstile_service.httpx, "post", fake_post)
    turnstile_service.verify_turnstile(None)
    turnstile_service.verify_turnstile("")
    assert called is False
    config.reset_settings_cache()


@pytest.mark.parametrize("bad_token", [None, "", "   ", "a" * 4097])
def test_turnstile_rejects_bad_tokens_when_enabled(monkeypatch, bad_token):
    monkeypatch.setenv("TURNSTILE_ENABLED", "true")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "ts-super-secret")
    config.reset_settings_cache()
    with pytest.raises(errors.AuthError) as exc_info:
        turnstile_service.verify_turnstile(bad_token, remote_ip="1.2.3.4")
    assert exc_info.value.code == "TURNSTILE_FAILED"
    assert exc_info.value.status == 400
    assert "ts-super-secret" not in str(exc_info.value.detail)
    config.reset_settings_cache()


@pytest.mark.parametrize(
    "outcome",
    [
        "connect_error",
        "timeout",
        "http_500",
        "bad_json",
        "success_false",
    ],
)
def test_turnstile_fail_closed_on_upstream_errors(monkeypatch, caplog, outcome):
    monkeypatch.setenv("TURNSTILE_ENABLED", "true")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "ts-never-leak-me")
    config.reset_settings_cache()

    def fake_post(url, data, timeout):
        assert url == turnstile_service.TURNSTILE_VERIFY_URL
        assert data["secret"] == "ts-never-leak-me"
        assert timeout == 8.0
        if outcome == "connect_error":
            raise httpx.ConnectError("boom ts-never-leak-me")
        if outcome == "timeout":
            raise httpx.TimeoutException("timed out")
        if outcome == "http_500":
            return SimpleNamespace(status_code=500, json=lambda: {})
        if outcome == "bad_json":
            def _bad():
                raise ValueError("not json")
            return SimpleNamespace(status_code=200, json=_bad)
        return SimpleNamespace(status_code=200, json=lambda: {"success": False})

    monkeypatch.setattr(turnstile_service.httpx, "post", fake_post)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(errors.AuthError) as exc_info:
            turnstile_service.verify_turnstile("valid-token", remote_ip="203.0.113.5")
    assert exc_info.value.code == "TURNSTILE_FAILED"
    assert exc_info.value.status == 400
    assert "ts-never-leak-me" not in caplog.text
    assert "ts-never-leak-me" not in exc_info.value.detail
    config.reset_settings_cache()


def test_turnstile_success(monkeypatch):
    monkeypatch.setenv("TURNSTILE_ENABLED", "true")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "ts-ok-secret")
    config.reset_settings_cache()
    captured = {}

    def fake_post(url, data, timeout):
        captured["url"] = url
        captured["data"] = data
        return SimpleNamespace(status_code=200, json=lambda: {"success": True})

    monkeypatch.setattr(turnstile_service.httpx, "post", fake_post)
    turnstile_service.verify_turnstile(" tok-123 ", remote_ip="198.51.100.2")
    assert captured["data"] == {
        "secret": "ts-ok-secret",
        "response": "tok-123",
        "remoteip": "198.51.100.2",
    }
    config.reset_settings_cache()


# ---------------------------------------------------------------------------
# Email sender tests
# ---------------------------------------------------------------------------


def test_log_email_sender(caplog):
    sender = email_service.LogEmailSender()
    with caplog.at_level(logging.INFO):
        sender.send_verification_code(
            to_email="alice@example.com",
            code="123456",
            purpose="REGISTER_VERIFY",
            language="zh",
        )
    assert "[EMAIL_LOG]" in caplog.text
    assert "purpose=REGISTER_VERIFY" in caplog.text
    assert "to=alice@example.com" in caplog.text
    assert "code=123456" in caplog.text


@pytest.mark.parametrize(
    ("purpose", "lang", "expected_snippet"),
    [
        ("REGISTER_VERIFY", "zh", "邮箱验证码"),
        ("REGISTER_VERIFY", "en", "Email Verification Code"),
        ("PASSWORD_RESET", "zh", "密码重置验证码"),
        ("PASSWORD_RESET", "en", "Password Reset Code"),
    ],
)
def test_resend_email_sender_templates(monkeypatch, purpose, lang, expected_snippet):
    captured = {}

    def fake_post(url, headers, json, timeout):
        captured["url"] = url
        captured["headers"] = headers
        captured["json"] = json
        captured["timeout"] = timeout
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(email_service.httpx, "post", fake_post)
    sender = email_service.ResendEmailSender(api_key="re_secret_123", email_from="noreply@example.com")
    sender.send_verification_code(to_email="bob@example.com", code="654321", purpose=purpose, language=lang)
    assert captured["url"] == email_service.RESEND_EMAILS_URL
    assert captured["headers"]["Authorization"] == "Bearer re_secret_123"
    assert captured["json"]["from"] == "noreply@example.com"
    assert captured["json"]["to"] == ["bob@example.com"]
    assert expected_snippet in captured["json"]["subject"]
    assert "654321" in captured["json"]["text"]
    assert captured["timeout"] == 10.0


def test_resend_email_sender_never_leaks_api_key(monkeypatch, caplog):
    secret = "re_top_secret_do_not_leak"
    sender = email_service.ResendEmailSender(api_key=secret, email_from="noreply@example.com")

    def raise_net(*args, **kwargs):
        raise httpx.ConnectError(f"failed with {secret}")

    monkeypatch.setattr(email_service.httpx, "post", raise_net)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as exc1:
            sender.send_verification_code(to_email="a@example.com", code="111111", purpose="REGISTER_VERIFY")
    assert secret not in str(exc1.value)
    assert secret not in caplog.text

    monkeypatch.setattr(email_service.httpx, "post", lambda *a, **kw: SimpleNamespace(status_code=401))
    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as exc2:
            sender.send_verification_code(to_email="a@example.com", code="111111", purpose="REGISTER_VERIFY")
    assert secret not in str(exc2.value)
    assert secret not in caplog.text


def test_get_email_sender_selection(monkeypatch):
    monkeypatch.setenv("EMAIL_PROVIDER", "log")
    config.reset_settings_cache()
    assert isinstance(email_service.get_email_sender(), email_service.LogEmailSender)

    monkeypatch.setenv("EMAIL_PROVIDER", "resend")
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "noreply@example.com")
    config.reset_settings_cache()
    assert isinstance(email_service.get_email_sender(), email_service.ResendEmailSender)
    config.reset_settings_cache()


# ---------------------------------------------------------------------------
# Code hashing helpers
# ---------------------------------------------------------------------------


def test_verification_code_generation_and_salted_hmac():
    code = auth_service.generate_verification_code()
    assert re.fullmatch(r"\d{6}", code)
    h1 = auth_service.hash_verification_code(code)
    h2 = auth_service.hash_verification_code(code)
    assert h1.startswith("hmac-sha256$")
    assert code not in h1
    assert h1 != h2  # distinct salts
    assert auth_service.verify_verification_code_hash(code, h1) is True
    assert auth_service.verify_verification_code_hash("000000" if code != "000000" else "999999", h1) is False
    assert auth_service.verify_verification_code_hash(code, "bad-format") is False


# ---------------------------------------------------------------------------
# Stateful in-memory fake DB for auth verification & reset flows
# ---------------------------------------------------------------------------


class _FakeAuthDB:
    def __init__(self):
        self.users: dict = {}
        self.codes: list[dict] = []
        self.sessions: list[dict] = []
        self.ledger: dict[str, dict] = {}
        self.trial_grant_emails: set[str] = set()
        self.limits: dict[tuple[str, str], dict] = {}
        self.commits = 0

    def add_user(self, email: str, password: str = "StrongPass!1", *, verified: bool = False, disabled: bool = False):
        uid = uuid4()
        now = datetime.now(timezone.utc)
        row = {
            "id": uid,
            "email_normalized": email,
            "username": email.split("@", 1)[0],
            "password_hash": security.password_hash(password),
            "role": "USER",
            "theme_preference": "system",
            "language_preference": "zh",
            "email_verified_at": now if verified else None,
            "trial_credits": 0,
            "paid_credits": 0,
            "disabled_at": now if disabled else None,
        }
        self.users[uid] = row
        return row

    def connect(self):
        db = self

        class _Tx:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        class _Conn:
            def transaction(self):
                return _Tx()

            def commit(self):
                db.commits += 1

            def execute(self, sql: str, params=()):
                s = " ".join(sql.split())
                if "pg_advisory_xact_lock" in s:
                    return _FakeCur()
                if s.startswith("INSERT INTO auth_limits"):
                    assert "DO UPDATE SET scope = EXCLUDED.scope" in s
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
                    return _FakeCur()
                if s.startswith("SELECT *, clock_timestamp() AS at FROM auth_limits"):
                    row = dict(db.limits[(params[0], params[1])])
                    row["at"] = datetime.now(timezone.utc)
                    return _FakeCur(row=row)
                if s.startswith("SELECT * FROM auth_limits"):
                    return _FakeCur(row=dict(db.limits[(params[0], params[1])]))
                if s.startswith("UPDATE auth_limits SET failure_count = failure_count + 1"):
                    limit, block_seconds, scope, subject = params
                    entry = db.limits[(scope, subject)]
                    entry["failure_count"] += 1
                    if entry["failure_count"] >= limit:
                        entry["blocked_until"] = datetime.now(timezone.utc) + timedelta(seconds=block_seconds)
                    return _FakeCur()
                if s.startswith("UPDATE auth_limits SET failure_count=1"):
                    scope, subject = params
                    entry = db.limits[(scope, subject)]
                    entry["failure_count"] = 1
                    entry["window_started_at"] = datetime.now(timezone.utc)
                    entry["blocked_until"] = None
                    return _FakeCur()
                if s.startswith("UPDATE auth_limits SET failure_count=failure_count+1"):
                    entry = db.limits[(params[0], params[1])]
                    entry["failure_count"] += 1
                    return _FakeCur()
                if s.startswith("UPDATE auth_limits SET window_started_at="):
                    now_val, scope, subject = params
                    entry = db.limits[(scope, subject)]
                    entry["window_started_at"] = now_val
                    entry["failure_count"] = 0
                    entry["blocked_until"] = None
                    return _FakeCur()
                if s.startswith("UPDATE auth_limits SET failure_count=0"):
                    entry = db.limits[(params[0], params[1])]
                    entry["failure_count"] = 0
                    entry["blocked_until"] = None
                    return _FakeCur()
                if s.startswith("DELETE FROM auth_limits WHERE scope IN"):
                    for sc in ("login_account", "reset_account"):
                        db.limits.pop((sc, params[0]), None)
                    return _FakeCur()
                if s.startswith("DELETE FROM auth_limits WHERE scope"):
                    db.limits.pop((params[0], params[1]), None)
                    return _FakeCur()
                if s.startswith("INSERT INTO users"):
                    email, username, pw_hash, _credits, lang = params
                    if any(u["email_normalized"] == email for u in db.users.values()):
                        return _FakeCur(row=None)
                    uid = uuid4()
                    row = {
                        "id": uid,
                        "email_normalized": email,
                        "username": username,
                        "password_hash": pw_hash,
                        "role": "USER",
                        "theme_preference": "system",
                        "language_preference": lang,
                        "email_verified_at": None,
                        "trial_credits": 0,
                        "paid_credits": 0,
                        "disabled_at": None,
                    }
                    db.users[uid] = row
                    return _FakeCur(row=dict(row))
                if "FROM users WHERE id = %s AND disabled_at IS NULL FOR UPDATE" in s or "FROM users WHERE id=%s AND disabled_at IS NULL FOR UPDATE" in s:
                    row = db.users.get(params[0])
                    if row and row["disabled_at"] is None:
                        return _FakeCur(row=dict(row))
                    return _FakeCur(row=None)
                if "FROM users WHERE email_normalized = %s FOR UPDATE" in s:
                    for u in db.users.values():
                        if u["email_normalized"] == params[0]:
                            return _FakeCur(row=dict(u))
                    return _FakeCur(row=None)
                if s.startswith("UPDATE users SET email_normalized=%s, email_verified_at=NULL"):
                    new_email, uid = params
                    row = db.users[uid]
                    row["email_normalized"] = new_email
                    row["email_verified_at"] = None
                    return _FakeCur(row=dict(row))
                if s.startswith("UPDATE users SET trial_credits = trial_credits + %s"):
                    delta, uid = params
                    db.users[uid]["trial_credits"] += delta
                    return _FakeCur()
                if s.startswith("UPDATE users SET email_verified_at = COALESCE"):
                    uid = params[0]
                    row = db.users[uid]
                    if row["email_verified_at"] is None:
                        row["email_verified_at"] = datetime.now(timezone.utc)
                    return _FakeCur(row=dict(row))
                if s.startswith("UPDATE users SET password_hash = %s"):
                    pw_hash, uid = params
                    db.users[uid]["password_hash"] = pw_hash
                    return _FakeCur()
                if s.startswith("DELETE FROM users WHERE id=%s"):
                    db.users.pop(params[0], None)
                    return _FakeCur()
                if s.startswith("SELECT 1 FROM tasks"):
                    return _FakeCur(row=None)
                if s.startswith("SELECT storage_key FROM media_assets"):
                    return _FakeCur(rows=[])
                if s.startswith("SELECT storage_key FROM upload_intents"):
                    return _FakeCur(rows=[])
                if s.startswith("INSERT INTO sessions"):
                    uid, token_hash, expires = params
                    sid = uuid4()
                    db.sessions.append({"id": sid, "user_id": uid, "token_hash": token_hash, "expires_at": expires, "revoked_at": None})
                    return _FakeCur()
                if s.startswith("UPDATE sessions SET revoked_at=now() WHERE token_hash="):
                    for sess in db.sessions:
                        if sess["token_hash"] == params[0] and sess["revoked_at"] is None:
                            sess["revoked_at"] = datetime.now(timezone.utc)
                    return _FakeCur()
                if s.startswith("UPDATE sessions SET revoked_at = now() WHERE user_id = %s"):
                    for sess in db.sessions:
                        if sess["user_id"] == params[0] and sess["revoked_at"] is None:
                            sess["revoked_at"] = datetime.now(timezone.utc)
                    return _FakeCur()
                if s.startswith("SELECT created_at FROM email_verification_codes"):
                    uid, email_norm, purpose = params
                    matches = [
                        c for c in db.codes
                        if c["user_id"] == uid and c["email_normalized"] == email_norm and c["purpose"] == purpose
                    ]
                    matches.sort(key=lambda c: c["created_at"], reverse=True)
                    return _FakeCur(row=dict(matches[0]) if matches else None)
                if s.startswith("UPDATE email_verification_codes SET consumed_at = now() WHERE user_id = %s"):
                    uid, purpose = params
                    for c in db.codes:
                        if c["user_id"] == uid and c["purpose"] == purpose and c["consumed_at"] is None:
                            c["consumed_at"] = datetime.now(timezone.utc)
                    return _FakeCur()
                if s.startswith("INSERT INTO email_verification_codes"):
                    uid, email_norm, purpose, code_hash, expires_at = params
                    db.codes.append({
                        "id": uuid4(),
                        "user_id": uid,
                        "email_normalized": email_norm,
                        "purpose": purpose,
                        "code_hash": code_hash,
                        "attempt_count": 0,
                        "expires_at": expires_at,
                        "consumed_at": None,
                        "created_at": datetime.now(timezone.utc),
                    })
                    return _FakeCur()
                if s.startswith("UPDATE email_verification_codes SET consumed_at=now() WHERE user_id=%s AND consumed_at IS NULL"):
                    uid = params[0]
                    for c in db.codes:
                        if c["user_id"] == uid and c["consumed_at"] is None:
                            c["consumed_at"] = datetime.now(timezone.utc)
                    return _FakeCur()
                if s.startswith("SELECT id, code_hash, attempt_count, expires_at FROM email_verification_codes"):
                    if "email_normalized = %s" in s:
                        uid, email_norm, purpose = params
                        matches = [
                            c for c in db.codes
                            if c["user_id"] == uid
                            and c["email_normalized"] == email_norm
                            and c["purpose"] == purpose
                            and c["consumed_at"] is None
                        ]
                    else:
                        uid, purpose = params
                        matches = [c for c in db.codes if c["user_id"] == uid and c["purpose"] == purpose and c["consumed_at"] is None]
                    matches.sort(key=lambda c: c["created_at"], reverse=True)
                    return _FakeCur(row=dict(matches[0]) if matches else None)
                if s.startswith("UPDATE email_verification_codes SET attempt_count = %s, consumed_at = now()"):
                    attempts, cid = params
                    for c in db.codes:
                        if c["id"] == cid:
                            c["attempt_count"] = attempts
                            c["consumed_at"] = datetime.now(timezone.utc)
                    return _FakeCur()
                if s.startswith("UPDATE email_verification_codes SET attempt_count = %s"):
                    attempts, cid = params
                    for c in db.codes:
                        if c["id"] == cid:
                            c["attempt_count"] = attempts
                    return _FakeCur()
                if s.startswith("UPDATE email_verification_codes SET consumed_at = now() WHERE id = %s"):
                    cid = params[0]
                    for c in db.codes:
                        if c["id"] == cid:
                            c["consumed_at"] = datetime.now(timezone.utc)
                    return _FakeCur()
                if s.startswith("SELECT 1 FROM credit_ledger WHERE event_key = %s"):
                    return _FakeCur(row={"?column?": 1} if params[0] in db.ledger else None)
                if s.startswith("INSERT INTO pending_object_deletes") or s.startswith("DELETE FROM pending_object_deletes"):
                    return _FakeCur()
                if s.startswith("UPDATE credit_ledger SET task_id = NULL, user_id = NULL"):
                    return _FakeCur()
                if s.startswith("INSERT INTO trial_grant_emails"):
                    digest = params[0]
                    if digest in db.trial_grant_emails:
                        return _FakeCur(row=None)
                    db.trial_grant_emails.add(digest)
                    return _FakeCur(row={"email_digest": digest})
                if s.startswith("INSERT INTO credit_ledger"):
                    uid, event_key, delta = params
                    if event_key in db.ledger:
                        return _FakeCur(row=None)
                    entry = {"id": uuid4(), "user_id": uid, "event_key": event_key, "delta": delta}
                    db.ledger[event_key] = entry
                    return _FakeCur(row={"id": entry["id"]})
                raise AssertionError(f"Unexpected SQL: {s}")

        @contextmanager
        def _ctx():
            yield _Conn()
            db.commits += 1

        return _ctx()


class _CaptureSender:
    def __init__(self, *, fail: bool = False):
        self.sent: list[dict] = []
        self.fail = fail

    def send_verification_code(self, *, to_email: str, code: str, purpose: str, language: str = "zh") -> None:
        if self.fail:
            raise RuntimeError("smtp down")
        self.sent.append({"to_email": to_email, "code": code, "purpose": purpose, "language": language})


def _principal_from(user_row: dict) -> auth_service.Principal:
    return auth_service.Principal(
        id=user_row["id"],
        email=user_row["email_normalized"],
        username=user_row["username"],
        role=user_row["role"],
        theme_preference=user_row["theme_preference"],
        language_preference=user_row["language_preference"],
        session_id=uuid4(),
        email_verified_at=user_row["email_verified_at"],
        trial_credits=user_row["trial_credits"],
        paid_credits=user_row["paid_credits"],
    )


def test_register_sends_hashed_code_and_survives_email_failure(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "true")
    monkeypatch.setenv("TURNSTILE_ENABLED", "false")
    config.reset_settings_cache()
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    resp = Response()
    result = auth_service.register_user(
        _make_request(),
        resp,
        email="new@example.com",
        password="StrongPassword!1",
        language_preference="en",
    )
    assert result["user"]["email_verified"] is False
    assert result["user"]["email_verified_at"] is None
    assert result["user"]["trial_credits"] == 0
    assert result["user"]["paid_credits"] == 0
    assert result["verification_email_sent"] is True
    assert len(sender.sent) == 1
    code = sender.sent[0]["code"]
    assert sender.sent[0]["purpose"] == "REGISTER_VERIFY"
    assert sender.sent[0]["language"] == "en"
    assert len(db.codes) == 1
    assert code not in db.codes[0]["code_hash"]
    assert auth_service.verify_verification_code_hash(code, db.codes[0]["code_hash"]) is True

    # Email failure does not deadlock registration.
    failing = _CaptureSender(fail=True)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: failing)
    result2 = auth_service.register_user(
        _make_request(host="127.0.0.2"),
        Response(),
        email="new2@example.com",
        password="StrongPassword!1",
    )
    assert result2["verification_email_sent"] is False
    assert result2["user"]["email"] == "new2@example.com"

    # Duplicate email registration MUST commit rate-limit failure before raising 409.
    before_commits = db.commits
    with pytest.raises(errors.ConflictError) as exc:
        auth_service.register_user(
            _make_request(host="127.0.0.2"),
            Response(),
            email="new2@example.com",
            password="StrongPassword!1",
        )
    assert exc.value.code == "REGISTRATION_UNAVAILABLE"
    assert db.commits > before_commits
    config.reset_settings_cache()


def test_verify_email_attempt_lockout_and_commit(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "true")
    monkeypatch.setenv("AUTH_ACCOUNT_LIMIT", "20")
    monkeypatch.setenv("AUTH_SOURCE_LIMIT", "20")
    config.reset_settings_cache()
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    reg = auth_service.register_user(_make_request(), Response(), email="v@example.com", password="StrongPassword!1")
    user_row = next(iter(db.users.values()))
    real_code = sender.sent[0]["code"]
    wrong_code = "000000" if real_code != "000000" else "999999"
    principal = _principal_from(user_row)

    for attempt in range(1, 5):
        before_commits = db.commits
        with pytest.raises(errors.AuthError) as exc:
            auth_service.verify_email_code(_make_request(), Response(), principal, wrong_code)
        assert exc.value.code == "INVALID_CODE"
        assert db.commits > before_commits
        assert db.codes[0]["attempt_count"] == attempt
        assert db.codes[0]["consumed_at"] is None

    # 5th failure locks and consumes the code.
    before_commits = db.commits
    with pytest.raises(errors.AuthError) as exc:
        auth_service.verify_email_code(_make_request(), Response(), principal, wrong_code)
    assert exc.value.code == "CODE_LOCKED"
    assert db.commits > before_commits
    assert db.codes[0]["attempt_count"] == 5
    assert db.codes[0]["consumed_at"] is not None

    # Even the real code cannot be used after lockout.
    with pytest.raises(errors.AuthError) as exc:
        auth_service.verify_email_code(_make_request(), Response(), principal, real_code)
    assert exc.value.code == "INVALID_CODE"
    config.reset_settings_cache()


def test_verify_email_expired_and_idempotent_trial_grant(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    monkeypatch.setenv("TRIAL_CREDITS_ON_VERIFY", "1")
    monkeypatch.setenv("AUTH_ACCOUNT_LIMIT", "20")
    monkeypatch.setenv("AUTH_SOURCE_LIMIT", "20")
    config.reset_settings_cache()
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    auth_service.register_user(_make_request(), Response(), email="g@example.com", password="StrongPassword!1")
    user_row = next(iter(db.users.values()))
    principal = _principal_from(user_row)
    code1 = sender.sent[0]["code"]

    # Expire code1
    db.codes[0]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=5)
    with pytest.raises(errors.AuthError) as exc:
        auth_service.verify_email_code(_make_request(), Response(), principal, code1)
    assert exc.value.code == "INVALID_CODE"
    assert db.codes[0]["consumed_at"] is not None

    # Issue fresh code (backdate prior created_at to pass cooldown)
    db.codes[0]["created_at"] = datetime.now(timezone.utc) - timedelta(seconds=120)
    resend = auth_service.resend_verification_code(_make_request(), Response(), principal)
    assert resend == {"ok": True, "verification_email_sent": True}
    code2 = sender.sent[1]["code"]

    # First verification succeeds and grants 1 trial credit.
    verified = auth_service.verify_email_code(_make_request(), Response(), principal, code2)
    assert verified["user"]["email_verified"] is True
    assert verified["user"]["trial_credits"] == 1
    assert f"trial_grant:{user_row['id']}" in db.ledger

    # Second verification is idempotent — no double grant.
    verified_again = auth_service.verify_email_code(_make_request(), Response(), principal, code2)
    assert verified_again["user"]["trial_credits"] == 1
    assert len(db.ledger) == 1

    # Re-registering the same email after deleting the account must NOT grant a second trial credit.
    db.users.clear()
    db.codes.clear()
    db.limits.clear()
    auth_service.register_user(_make_request(), Response(), email="g@example.com", password="StrongPassword!1")
    new_row = next(iter(db.users.values()))
    new_principal = _principal_from(new_row)
    code3 = sender.sent[-1]["code"]
    reverified = auth_service.verify_email_code(_make_request(), Response(), new_principal, code3)
    assert reverified["user"]["email_verified"] is True
    assert reverified["user"]["trial_credits"] == 0
    assert len(db.ledger) == 1

    # Already-granted user who changes email & verifies new email must NOT pollute trial_grant_emails.
    orig_user = db.add_user("granted@example.com", verified=False)
    orig_digest = security.subject_digest("granted@example.com")
    db.trial_grant_emails.add(orig_digest)
    db.ledger[f"trial_grant:{orig_user['id']}"] = {"id": uuid4(), "user_id": orig_user["id"], "event_key": f"trial_grant:{orig_user['id']}", "delta": 1}
    # Simulate user changed email to new-email@example.com and verifies it
    orig_user["email_normalized"] = "new-email@example.com"
    db.codes.clear()
    db.codes.append({
        "id": uuid4(), "user_id": orig_user["id"], "email_normalized": "new-email@example.com",
        "purpose": "REGISTER_VERIFY", "code_hash": auth_service.hash_verification_code("112233"),
        "attempt_count": 0, "expires_at": datetime.now(timezone.utc) + timedelta(minutes=15),
        "consumed_at": None, "created_at": datetime.now(timezone.utc),
    })
    auth_service.verify_email_code(_make_request(), Response(), _principal_from(orig_user), "112233")
    assert security.subject_digest("new-email@example.com") not in db.trial_grant_emails

    # Already-verified resend returns 409.
    with pytest.raises(errors.ConflictError) as exc:
        auth_service.resend_verification_code(_make_request(), Response(), new_principal)
    assert exc.value.code == "ALREADY_VERIFIED"
    config.reset_settings_cache()


def test_resend_verification_cooldown(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    config.reset_settings_cache()
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    auth_service.register_user(_make_request(), Response(), email="cd@example.com", password="StrongPassword!1")
    principal = _principal_from(next(iter(db.users.values())))
    before_commits = db.commits
    with pytest.raises(errors.RateLimitError) as exc:
        auth_service.resend_verification_code(_make_request(), Response(), principal)
    assert exc.value.status == 429
    assert exc.value.headers == {"Retry-After": "60"}
    assert db.commits > before_commits


def test_forgot_and_reset_password_anti_enumeration_and_session_revocation(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    monkeypatch.setenv("AUTH_ACCOUNT_LIMIT", "20")
    monkeypatch.setenv("AUTH_SOURCE_LIMIT", "20")
    config.reset_settings_cache()
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    # Missing email still returns ok: True without sending email.
    assert auth_service.forgot_password(_make_request(), Response(), email="nobody@example.com") == {"ok": True}
    assert sender.sent == []

    # Disabled user also returns ok: True without sending email.
    disabled = db.add_user("disabled@example.com", disabled=True)
    assert auth_service.forgot_password(_make_request(), Response(), email=disabled["email_normalized"]) == {"ok": True}
    assert sender.sent == []

    # Active user receives reset code.
    active = db.add_user("active@example.com", password="OldPassword!1", verified=True)
    # Seed two active sessions to verify full revocation.
    db.sessions.append({"id": uuid4(), "user_id": active["id"], "token_hash": "t1", "expires_at": datetime.now(timezone.utc) + timedelta(hours=1), "revoked_at": None})
    db.sessions.append({"id": uuid4(), "user_id": active["id"], "token_hash": "t2", "expires_at": datetime.now(timezone.utc) + timedelta(hours=1), "revoked_at": None})

    assert auth_service.forgot_password(_make_request(), Response(), email="active@example.com") == {"ok": True}
    assert len(sender.sent) == 1
    assert sender.sent[0]["purpose"] == "PASSWORD_RESET"
    reset_code = sender.sent[0]["code"]

    # Cooldown still returns ok: True without sending second email.
    assert auth_service.forgot_password(_make_request(), Response(), email="active@example.com") == {"ok": True}
    assert len(sender.sent) == 1

    # Reset for missing user returns same INVALID_CODE error.
    with pytest.raises(errors.AuthError) as exc_missing:
        auth_service.reset_password(_make_request(), Response(), email="nobody@example.com", code="123456", new_password="NewPassword!2")
    assert exc_missing.value.code == "INVALID_CODE"

    # BackgroundTasks schedules email asynchronously (no synchronous send during response).
    bg = BackgroundTasks()
    db.codes[0]["created_at"] = datetime.now(timezone.utc) - timedelta(seconds=120)
    assert auth_service.forgot_password(_make_request(), Response(), email="active@example.com", background_tasks=bg) == {"ok": True}
    assert len(sender.sent) == 1  # not sent synchronously yet!
    assert len(bg.tasks) == 1
    bg.tasks[0].func(*bg.tasks[0].args, **bg.tasks[0].kwargs)
    assert len(sender.sent) == 2
    reset_code = sender.sent[1]["code"]

    # Seed login_account limit to verify reset clears it.
    login_key = ("login_account", security.subject_digest("active@example.com"))
    db.limits[login_key] = {
        "scope": "login_account",
        "subject_hash": login_key[1],
        "window_started_at": datetime.now(timezone.utc),
        "failure_count": 4,
        "blocked_until": datetime.now(timezone.utc) + timedelta(minutes=10),
    }

    assert auth_service.reset_password(
        _make_request(),
        Response(),
        email="active@example.com",
        code=reset_code,
        new_password="NewPassword!2",
    ) == {"ok": True}
    assert security.verify_password("NewPassword!2", db.users[active["id"]]["password_hash"]) is True
    assert all(s["revoked_at"] is not None for s in db.sessions if s["user_id"] == active["id"])
    assert login_key not in db.limits
    assert db.codes[0]["consumed_at"] is not None
    config.reset_settings_cache()


def test_update_email_resets_verification_and_delete_account_clean(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "true")
    config.reset_settings_cache()
    monkeypatch.setattr(account_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    user_row = db.add_user("old@example.com", password="CurrentPassword!1", verified=True)
    # Seed an unconsumed PASSWORD_RESET code sent to old@example.com
    stale_reset_code = "246810"
    db.codes.append({
        "id": uuid4(),
        "user_id": user_row["id"],
        "email_normalized": "old@example.com",
        "purpose": "PASSWORD_RESET",
        "code_hash": auth_service.hash_verification_code(stale_reset_code),
        "attempt_count": 0,
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=15),
        "consumed_at": None,
        "created_at": datetime.now(timezone.utc) - timedelta(minutes=2),
    })
    principal = _principal_from(user_row)
    res = account_service.update_email(principal, "CurrentPassword!1", "new@example.com", _make_request(), Response())
    assert res["user"]["email"] == "new@example.com"
    assert res["user"]["email_verified"] is False
    assert res["user"]["email_verified_at"] is None
    assert res["verification_email_sent"] is True
    assert db.codes[0]["consumed_at"] is not None  # stale reset code invalidated
    assert len(sender.sent) == 1
    assert sender.sent[0]["to_email"] == "new@example.com"

    # Old reset code cannot be used against new email either.
    with pytest.raises(errors.AuthError) as exc_stale:
        auth_service.reset_password(_make_request(), Response(), email="new@example.com", code=stale_reset_code, new_password="NewPassword!9")
    assert exc_stale.value.code == "INVALID_CODE"

    # Repeated update_email hits actor fixed-window rate limit (5 per window).
    for i in range(4):
        with pytest.raises(errors.AuthError):
            account_service.update_email(_principal_from(db.users[user_row["id"]]), "wrong", f"t{i}@example.com", _make_request(), Response())
    with pytest.raises(errors.RateLimitError) as exc_rl:
        account_service.update_email(_principal_from(db.users[user_row["id"]]), "CurrentPassword!1", "t5@example.com", _make_request(), Response())
    assert exc_rl.value.status == 429

    # Reset rate limits so delete_account can proceed.
    db.limits.clear()

    # delete_account must not reference removed multi-account helpers.
    resp = Response()
    account_service.delete_account(_principal_from(db.users[user_row["id"]]), "CurrentPassword!1", _make_request(), resp)
    assert user_row["id"] not in db.users
    assert resp.headers["Cache-Control"] == "no-store"
    assert auth_service.COOKIE_NAME in resp.headers.get("set-cookie", "")
    config.reset_settings_cache()


def test_reset_password_lockout_hides_account_existence(monkeypatch):
    db = _FakeAuthDB()
    sender = _CaptureSender()
    monkeypatch.setenv("AUTH_ACCOUNT_LIMIT", "20")
    monkeypatch.setenv("AUTH_SOURCE_LIMIT", "20")
    config.reset_settings_cache()
    monkeypatch.setattr(auth_service.database, "connect", db.connect)
    monkeypatch.setattr(auth_service.email_service, "get_email_sender", lambda: sender)

    db.add_user("lock@example.com", password="OldPassword!1", verified=True)
    auth_service.forgot_password(_make_request(), Response(), email="lock@example.com")
    real_code = sender.sent[0]["code"]
    wrong_code = "000000" if real_code != "000000" else "999999"

    for attempt in range(1, 6):
        with pytest.raises(errors.AuthError) as exc:
            auth_service.reset_password(_make_request(), Response(), email="lock@example.com", code=wrong_code, new_password="NewPassword!2")
        # Must remain INVALID_CODE even on 5th failed attempt (anti-enumeration).
        assert exc.value.code == "INVALID_CODE"
        assert exc.value.status == 400
        assert db.codes[0]["attempt_count"] == attempt

    # Code is locked/consumed in DB after 5th failure.
    assert db.codes[0]["consumed_at"] is not None
    with pytest.raises(errors.AuthError) as exc_after:
        auth_service.reset_password(_make_request(), Response(), email="lock@example.com", code=real_code, new_password="NewPassword!2")
    assert exc_after.value.code == "INVALID_CODE"
    config.reset_settings_cache()


def test_reset_password_acquires_login_account_before_users(monkeypatch):
    events: list[str] = []

    class _Conn:
        def commit(self):
            pass

        def execute(self, sql: str, params=()):
            s = " ".join(sql.split())
            if "pg_advisory_xact_lock" in s:
                events.append("advisory_lock")
                return _FakeCur()
            if s.startswith("INSERT INTO auth_limits"):
                events.append(f"limit:{params[0]}")
                return _FakeCur()
            if s.startswith("SELECT * FROM auth_limits"):
                return _FakeCur(row={"window_started_at": datetime.now(timezone.utc), "failure_count": 0, "blocked_until": None})
            if "FROM users WHERE email_normalized = %s FOR UPDATE" in s:
                events.append("lock_user")
                return _FakeCur(row=None)
            if s.startswith("UPDATE auth_limits SET failure_count"):
                return _FakeCur()
            raise AssertionError(f"Unexpected SQL: {s}")

    @contextmanager
    def fake_connect():
        yield _Conn()

    monkeypatch.setattr(auth_service.database, "connect", fake_connect)
    with pytest.raises(errors.AuthError) as exc:
        auth_service.reset_password(_make_request(), Response(), email="ord@example.com", code="123456", new_password="StrongPassword!1")
    assert exc.value.code == "INVALID_CODE"
    limit_events = [e for e in events if e.startswith("limit:")]
    assert limit_events[:3] == ["limit:login_account", "limit:reset_account", "limit:reset_source"]
    assert events.index("limit:login_account") < events.index("lock_user")


def test_public_config_exposes_saas_fields(monkeypatch):
    monkeypatch.setenv("TURNSTILE_ENABLED", "true")
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "0xSiteKey")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "0xSecretKey")
    monkeypatch.setenv("EMAIL_VERIFICATION_REQUIRED", "true")
    monkeypatch.setenv("TRIAL_CREDITS_ON_VERIFY", "2")
    monkeypatch.setenv("TRIAL_MAX_DURATION_SECONDS", "600")
    monkeypatch.setenv("PRESIGNED_UPLOAD_ENABLED", "true")
    monkeypatch.setenv("LEGACY_DIRECT_UPLOAD_ENABLED", "false")
    config.reset_settings_cache()

    client = TestClient(create_app())
    resp = client.get("/config/public")
    assert resp.status_code == 200
    data = resp.json()
    assert data["turnstile_enabled"] is True
    assert data["turnstile_site_key"] == "0xSiteKey"
    assert "0xSecretKey" not in str(data)
    assert data["email_verification_required"] is True
    assert data["trial_credits_on_verify"] == 2
    assert data["trial_max_duration_seconds"] == 600
    assert data["presigned_upload_enabled"] is True
    assert data["legacy_direct_upload_enabled"] is False

    # Bad verification code format returns 422
    assert client.post("/auth/reset-password", json={"email": "a@example.com", "code": "abc", "new_password": "Password123"}).status_code == 422
    config.reset_settings_cache()
