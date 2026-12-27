"""Unit tests for global/personal model providers, Fernet secrets, SSRF, and OpenAI ASR parsing."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.ai.asr.openai_compat import parse_transcription_response
from app.ai.contracts import AdapterError, MODEL_ID_PATTERN, TranscriptSegment
from app.ai.http_transport import valid_identifier, validate_outbound_url
from app.core import config, secrets
from app.core.errors import AppError, ConflictError, ForbiddenError
from app.services import model_provider_service as mps


def _reset_settings_env(monkeypatch, **overrides):
    defaults = {
        "MODEL_SECRET_ENCRYPTION_KEY": "test-encryption-master-key-123456",
        "AUTH_COOKIE_SECURE": "false",
        "ALLOW_PRIVATE_MODEL_URLS": "false",
        "DATABASE_URL": "postgresql://u:p@localhost:5432/db",
    }
    defaults.update(overrides)
    for k, v in defaults.items():
        monkeypatch.setenv(k, v)
    config.reset_settings_cache()


def test_secrets_fernet_encrypt_decrypt_and_tamper(monkeypatch):
    _reset_settings_env(monkeypatch)
    plain = "sk-proj-abcDEF1234567890"
    enc = secrets.encrypt_secret(plain)
    assert enc.startswith("fernet:")
    assert plain not in enc
    assert secrets.decrypt_secret(enc) == plain

    tampered = enc[:-2] + ("AA" if not enc.endswith("AA") else "BB")
    with pytest.raises(ValueError):
        secrets.decrypt_secret(tampered)


def test_secrets_mask_api_key():
    assert secrets.mask_api_key("") == ""
    assert secrets.mask_api_key("abcd") == "****"
    assert secrets.mask_api_key("abcdef") == "****ef"
    assert secrets.mask_api_key("sk-1234567890abcd") == "sk-****abcd"
    assert secrets.mask_api_key("gsk_1234567890wxyz") == "gsk****wxyz"


def test_secrets_missing_key_errors_in_production(monkeypatch):
    _reset_settings_env(monkeypatch, MODEL_SECRET_ENCRYPTION_KEY="", AUTH_COOKIE_SECURE="true")
    with pytest.raises(AppError) as exc:
        secrets.encrypt_secret("sk-test-1234")
    assert exc.value.code == "ENCRYPTION_KEY_MISSING"
    assert exc.value.status == 503


@pytest.mark.parametrize(
    "model_id",
    [
        "gpt-4o",
        "Qwen/Qwen2.5-VL-72B-Instruct",
        "FunAudioLLM/SenseVoiceSmall",
        "openai/gpt-4o:free",
    ],
)
def test_model_id_patterns_allow_slashes(model_id):
    assert MODEL_ID_PATTERN.fullmatch(model_id)
    assert valid_identifier(model_id) == model_id


def test_ssrf_blocks_private_and_allows_override(monkeypatch):
    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="false")
    for url in ("http://127.0.0.1:11434/v1", "http://localhost:8000/v1", "http://192.168.1.10/v1"):
        with pytest.raises(ValueError):
            validate_outbound_url(url)

    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="true")
    assert validate_outbound_url("http://127.0.0.1:11434/v1") == ("http", "127.0.0.1", 11434, "/v1")


def test_openai_asr_response_parsing():
    segs = parse_transcription_response(
        {"segments": [{"start": 1.0, "end": 4.5, "text": " Hello "}, {"start": 5.0, "end": 8.0, "text": "World"}]},
        chunk_offset=60.0,
        chunk_end=120.0,
        total_duration=180.0,
    )
    assert segs == [TranscriptSegment(61.0, 64.5, "Hello"), TranscriptSegment(65.0, 68.0, "World")]
    assert parse_transcription_response({"text": "Only text"}, chunk_offset=10.0, chunk_end=30.0, total_duration=30.0) == [
        TranscriptSegment(10.0, 30.0, "Only text")
    ]
    with pytest.raises(AdapterError):
        parse_transcription_response({"unexpected": 1}, chunk_offset=0.0, chunk_end=10.0, total_duration=10.0)


class _FakeCursor:
    def __init__(self, row=None, rows=None):
        self._row = row
        self._rows = rows if rows is not None else ([] if row is None else [row])

    def fetchone(self):
        return self._row

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, db):
        self.db = db

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        if "INSERT INTO model_providers" in s and "RETURNING *" in s:
            scope, owner_id, category, name, protocol, base_url, enc_key, hint, vision, disc, sel, sort_order = params
            pid = uuid4()
            row = {
                "id": pid,
                "scope": scope,
                "owner_user_id": owner_id,
                "category": category,
                "name": name,
                "protocol": protocol,
                "base_url": base_url,
                "api_key_encrypted": enc_key,
                "api_key_hint": hint,
                "supports_vision": bool(vision),
                "discovered_models": list(disc.obj),
                "selected_models": list(sel.obj),
                "enabled": False,
                "verified": False,
                "verified_at": None,
                "last_test_error": None,
                "sort_order": sort_order,
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            }
            self.db.providers[pid] = row
            return _FakeCursor(row=dict(row))

        if s == "SELECT * FROM model_providers WHERE id=%s":
            row = self.db.providers.get(params[0])
            return _FakeCursor(row=dict(row) if row else None)

        if "WHERE scope = 'global' OR owner_user_id = %s" in s:
            uid = params[0]
            rows = [
                dict(r) for r in self.db.providers.values()
                if r["scope"] == "global" or str(r["owner_user_id"]) == str(uid)
            ]
            return _FakeCursor(rows=rows)

        if "SELECT provider_id, enabled FROM user_global_provider_prefs WHERE user_id=%s" in s:
            uid = params[0]
            rows = [
                {"provider_id": pid, "enabled": val}
                for (u, pid), val in self.db.prefs.items()
                if str(u) == str(uid)
            ]
            return _FakeCursor(rows=rows)

        if "INSERT INTO user_global_provider_prefs" in s:
            uid, pid, en = params
            self.db.prefs[(str(uid), pid)] = bool(en)
            return _FakeCursor()

        if "UPDATE model_providers SET enabled=false" in s:
            row = self.db.providers[params[0]]
            row["enabled"] = False
            return _FakeCursor(row=dict(row))

        if "UPDATE model_providers SET enabled=true, selected_models=%s" in s:
            sel, pid = params
            row = self.db.providers[pid]
            row["enabled"] = True
            row["selected_models"] = list(sel.obj)
            return _FakeCursor(row=dict(row))

        if "UPDATE model_providers SET discovered_models=%s, selected_models=%s, verified=true" in s:
            disc, sel, enabled, pid = params
            row = self.db.providers[pid]
            row["discovered_models"] = list(disc.obj)
            row["selected_models"] = list(sel.obj)
            row["verified"] = True
            row["verified_at"] = datetime.now(timezone.utc)
            row["enabled"] = bool(enabled)
            row["last_test_error"] = None
            return _FakeCursor(row=dict(row))

        if "UPDATE model_providers SET name=%s, protocol=%s, base_url=%s" in s:
            (name, protocol, base_url, enc_key, hint, vision, disc, sel, enabled, verified, verified_at, err, pid) = params
            row = self.db.providers[pid]
            row.update({
                "name": name,
                "protocol": protocol,
                "base_url": base_url,
                "api_key_encrypted": enc_key,
                "api_key_hint": hint,
                "supports_vision": bool(vision),
                "discovered_models": list(disc.obj),
                "selected_models": list(sel.obj),
                "enabled": bool(enabled),
                "verified": bool(verified),
                "verified_at": verified_at,
                "last_test_error": err,
            })
            return _FakeCursor(row=dict(row))

        if "DELETE FROM model_providers WHERE id=%s" in s:
            self.db.providers.pop(params[0], None)
            return _FakeCursor()

        raise AssertionError(f"Unexpected SQL: {s}")


class _FakeDB:
    def __init__(self):
        self.providers = {}
        self.prefs = {}

    @contextmanager
    def connect(self, bounded=True):
        yield _FakeConn(self)


def test_global_and_personal_provider_rbac(monkeypatch):
    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="true")
    fake_db = _FakeDB()
    monkeypatch.setattr(mps.database, "connect", fake_db.connect)

    admin_id = uuid4()
    user_id = uuid4()

    # Starts completely empty (zero hardcoded built-ins).
    assert mps.list_providers(user_id, "USER") == []

    # Regular user cannot create a global provider.
    with pytest.raises(ForbiddenError):
        mps.create_provider(user_id, "USER", scope="global", category="video", name="Shared")

    # Admin creates and verifies a global provider.
    g = mps.create_provider(
        admin_id,
        "ADMIN",
        scope="global",
        category="video",
        name="SharedOpenAI",
        base_url="https://api.example.com/v1",
        api_key="sk-global-123456",
    )
    with patch.object(mps, "probe_provider", return_value=(["Qwen/Qwen2.5-VL-72B-Instruct"], None)):
        tested = mps.test_provider(admin_id, "ADMIN", g["id"])
    assert tested["ok"] is True
    assert tested["provider"]["enabled"] is True

    # Regular user sees masked summary and cannot edit or delete it.
    u_list = mps.list_providers(user_id, "USER")
    assert len(u_list) == 1
    assert u_list[0]["scope"] == "global"
    assert u_list[0]["can_edit"] is False
    assert u_list[0]["can_delete"] is False
    assert "base_url" not in u_list[0]
    with pytest.raises(ForbiddenError):
        mps.update_provider(user_id, "USER", g["id"], {"name": "hack"})
    with pytest.raises(ForbiddenError):
        mps.delete_provider(user_id, "USER", g["id"])

    # User can toggle global provider off only for themselves.
    off = mps.toggle_provider(user_id, "USER", g["id"], False)
    assert off["enabled"] is False
    assert mps.list_providers(admin_id, "ADMIN")[0]["enabled"] is True

    # Personal provider cannot be enabled until verified.
    p = mps.create_provider(user_id, "USER", scope="personal", category="video", name="Mine")
    with pytest.raises(ConflictError) as exc:
        mps.toggle_provider(user_id, "USER", p["id"], True)
    assert exc.value.code == "PROVIDER_NOT_VERIFIED"

    # Optional ASR returns (None, None) when user has no enabled ASR provider.
    with fake_db.connect() as conn:
        assert mps.validate_user_model_choice(conn, user_id, "USER", "asr", None, None, optional=True) == (None, None)

    # Admin can delete global provider.
    mps.delete_provider(admin_id, "ADMIN", g["id"])
    assert len(mps.list_providers(admin_id, "ADMIN")) == 0
