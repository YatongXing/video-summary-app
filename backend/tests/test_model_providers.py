"""Unit tests for model provider management, encryption, SSRF protection, and OpenAI ASR adapter."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import re
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from app.ai.asr.base import ASR_MODEL_ID_PATTERN
from app.ai.asr.openai_compat import (
    OpenAICompatibleAsrAdapter,
    encode_multipart_transcription,
    parse_transcription_response,
)
from app.ai.contracts import AdapterError, TranscriptSegment
from app.ai.http_transport import ID_PATTERN, valid_identifier, validate_outbound_url
from app.ai.models.registry import MODEL_ID_PATTERN
from app.core import config, secrets
from app.core.errors import AppError, ConflictError, ForbiddenError
from app.services import model_provider_service as mps


def _reset_settings_env(monkeypatch, **overrides):
    defaults = {
        "MODEL_SECRET_ENCRYPTION_KEY": "test-encryption-master-key-123456",
        "AUTH_COOKIE_SECURE": "false",
        "ALLOW_PRIVATE_MODEL_URLS": "false",
        "DASHSCOPE_API_KEY": "",
        "DATABASE_URL": "postgresql://u:p@localhost:5432/db",
    }
    defaults.update(overrides)
    for k, v in defaults.items():
        monkeypatch.setenv(k, v)
    config.reset_settings_cache()


# ---------------------------------------------------------------------------
# 1. Secrets encryption & masking
# ---------------------------------------------------------------------------

def test_secrets_encrypt_decrypt_and_tamper(monkeypatch):
    _reset_settings_env(monkeypatch)
    plain = "sk-proj-abcDEF1234567890"
    enc = secrets.encrypt_secret(plain)
    assert enc.startswith("v1:")
    assert plain not in enc
    assert secrets.decrypt_secret(enc) == plain

    # Tampering should fail MAC verification.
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


def test_secrets_dev_fallback_deterministic(monkeypatch):
    _reset_settings_env(monkeypatch, MODEL_SECRET_ENCRYPTION_KEY="", AUTH_COOKIE_SECURE="false")
    enc = secrets.encrypt_secret("sk-dev-value-9999")
    # Simulate process restart with same DATABASE_URL.
    config.reset_settings_cache()
    assert secrets.decrypt_secret(enc) == "sk-dev-value-9999"


# ---------------------------------------------------------------------------
# 2. Model ID regex allowing '/'
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "model_id",
    [
        "gpt-4o",
        "qwen3.8-omni-flash",
        "Qwen/Qwen2.5-VL-72B-Instruct",
        "FunAudioLLM/SenseVoiceSmall",
        "openai/gpt-4o:free",
        "accounts/fireworks/models/llama-v3",
    ],
)
def test_model_id_patterns_allow_slashes(model_id):
    assert MODEL_ID_PATTERN.fullmatch(model_id)
    assert ASR_MODEL_ID_PATTERN.fullmatch(model_id)
    assert re.fullmatch(ID_PATTERN, model_id)
    assert valid_identifier(model_id) == model_id


def test_model_id_patterns_reject_invalid():
    for bad in ("", "has space", "bad?query", "bad#hash", "a" * 129):
        assert not MODEL_ID_PATTERN.fullmatch(bad)
        assert not ASR_MODEL_ID_PATTERN.fullmatch(bad)


# ---------------------------------------------------------------------------
# 3. SSRF protection (validate_outbound_url)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434/v1",
        "http://localhost:8000/v1",
        "http://10.0.0.5:8080/v1",
        "http://192.168.1.10/v1",
        "http://172.16.0.1/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]:11434/v1",
    ],
)
def test_ssrf_blocks_private_and_loopback(monkeypatch, url):
    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="false")
    with pytest.raises(ValueError):
        validate_outbound_url(url)


def test_ssrf_blocks_dns_rebinding_to_loopback(monkeypatch):
    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="false")
    fake_addr = [(2, 1, 6, "", ("127.0.0.1", 443))]
    with patch("app.ai.http_transport.socket.getaddrinfo", return_value=fake_addr):
        with pytest.raises(ValueError, match="private or loopback"):
            validate_outbound_url("https://evil.example.com/v1")


def test_ssrf_allows_public_ip_and_override(monkeypatch):
    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="false")
    fake_public = [(2, 1, 6, "", ("93.184.216.34", 443))]
    with patch("app.ai.http_transport.socket.getaddrinfo", return_value=fake_public):
        scheme, host, port, path = validate_outbound_url("https://api.example.com/v1/")
        assert (scheme, host, port, path) == ("https", "api.example.com", None, "/v1")

    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="true")
    scheme, host, port, path = validate_outbound_url("http://127.0.0.1:11434/v1")
    assert (scheme, host, port, path) == ("http", "127.0.0.1", 11434, "/v1")


# ---------------------------------------------------------------------------
# 4. OpenAICompatibleAsrAdapter helpers
# ---------------------------------------------------------------------------

def test_openai_asr_multipart_and_parsing():
    body, ct = encode_multipart_transcription(
        "audio.m4a",
        b"FAKEAUDIO",
        "audio/mp4",
        "FunAudioLLM/SenseVoiceSmall",
        response_format="verbose_json",
        boundary="TESTBND",
    )
    assert ct == "multipart/form-data; boundary=TESTBND"
    assert b'name="model"\r\n\r\nFunAudioLLM/SenseVoiceSmall\r\n' in body
    assert b'name="response_format"\r\n\r\nverbose_json\r\n' in body
    assert b"FAKEAUDIO" in body

    # verbose_json with chunk offset
    segs = parse_transcription_response(
        {"segments": [{"start": 1.0, "end": 4.5, "text": " Hello "}, {"start": 5.0, "end": 8.0, "text": "World"}]},
        chunk_offset=60.0,
        chunk_end=120.0,
        total_duration=180.0,
    )
    assert segs == [
        TranscriptSegment(61.0, 64.5, "Hello"),
        TranscriptSegment(65.0, 68.0, "World"),
    ]

    # Plain JSON fallback
    plain_segs = parse_transcription_response(
        {"text": "Only text here"},
        chunk_offset=10.0,
        chunk_end=30.0,
        total_duration=30.0,
    )
    assert plain_segs == [TranscriptSegment(10.0, 30.0, "Only text here")]

    # Invalid payload
    with pytest.raises(AdapterError):
        parse_transcription_response({"unexpected": 1}, chunk_offset=0.0, chunk_end=10.0, total_duration=10.0)


# ---------------------------------------------------------------------------
# 5. Model Provider Service state machine & RBAC (in-memory fake DB)
# ---------------------------------------------------------------------------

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
        if "INSERT INTO model_providers" in s and "builtin_key" in s and "ON CONFLICT (builtin_key) DO NOTHING" in s:
            key, name, base_url, disc, sel, enabled, verified, _ = params
            if key not in self.db.by_builtin:
                pid = uuid4()
                row = {
                    "id": pid,
                    "owner_user_id": None,
                    "builtin_key": key,
                    "category": "video" if key == mps.BUILTIN_VIDEO_KEY else "asr",
                    "provider_type": "built-in",
                    "name": name,
                    "protocol": "openai_compat" if key == mps.BUILTIN_VIDEO_KEY else "dashscope_filetrans",
                    "base_url": base_url,
                    "api_key_encrypted": None,
                    "api_key_hint": "",
                    "supports_vision": key == mps.BUILTIN_VIDEO_KEY,
                    "discovered_models": list(disc.obj),
                    "selected_models": list(sel.obj),
                    "enabled": bool(enabled),
                    "verified": bool(verified),
                    "verified_at": datetime.now(timezone.utc) if verified else None,
                    "last_test_error": None,
                    "sort_order": 10,
                    "created_at": datetime.now(timezone.utc),
                    "updated_at": datetime.now(timezone.utc),
                }
                self.db.providers[pid] = row
                self.db.by_builtin[key] = pid
            return _FakeCursor()

        if "INSERT INTO model_providers" in s and "RETURNING *" in s:
            owner_id, category, name, protocol, base_url, enc_key, hint, vision, disc, sel = params
            pid = uuid4()
            row = {
                "id": pid,
                "owner_user_id": owner_id,
                "builtin_key": None,
                "category": category,
                "provider_type": "custom",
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
                "sort_order": 100,
                "created_at": datetime.now(timezone.utc),
                "updated_at": datetime.now(timezone.utc),
            }
            self.db.providers[pid] = row
            return _FakeCursor(row=dict(row))

        if s == "SELECT * FROM model_providers WHERE id=%s":
            row = self.db.providers.get(params[0])
            return _FakeCursor(row=dict(row) if row else None)

        if "SELECT * FROM model_providers WHERE provider_type = 'built-in' OR owner_user_id = %s" in s:
            uid = params[0]
            rows = [
                dict(r) for r in self.db.providers.values()
                if r["provider_type"] == "built-in" or str(r["owner_user_id"]) == str(uid)
            ]
            rows.sort(key=lambda r: (r["category"], r["sort_order"], r["created_at"]))
            return _FakeCursor(rows=rows)

        if "SELECT provider_id, enabled FROM user_builtin_provider_prefs WHERE user_id=%s" in s:
            uid = params[0]
            rows = [
                {"provider_id": pid, "enabled": val}
                for (u, pid), val in self.db.prefs.items()
                if str(u) == str(uid)
            ]
            return _FakeCursor(rows=rows)

        if "INSERT INTO user_builtin_provider_prefs" in s:
            uid, pid, en = params
            self.db.prefs[(str(uid), pid)] = bool(en)
            return _FakeCursor()

        if "UPDATE model_providers SET enabled=false, updated_at=now() WHERE id=%s RETURNING *" in s:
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

        if "UPDATE model_providers SET verified=false, verified_at=NULL, enabled=false, last_test_error=%s" in s:
            err, pid = params
            row = self.db.providers[pid]
            row["verified"] = False
            row["verified_at"] = None
            row["enabled"] = False
            row["last_test_error"] = err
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
                "updated_at": datetime.now(timezone.utc),
            })
            return _FakeCursor(row=dict(row))

        if "DELETE FROM model_providers WHERE id=%s" in s:
            self.db.providers.pop(params[0], None)
            return _FakeCursor()

        raise AssertionError(f"Unexpected SQL in fake DB: {s}")


class _FakeDB:
    def __init__(self):
        self.providers = {}
        self.by_builtin = {}
        self.prefs = {}

    @contextmanager
    def connect(self, bounded=True):
        yield _FakeConn(self)


def test_provider_state_machine_and_rbac(monkeypatch):
    _reset_settings_env(monkeypatch, DASHSCOPE_API_KEY="sk-dashscope-env-key-1234", ALLOW_PRIVATE_MODEL_URLS="true")
    fake_db = _FakeDB()
    monkeypatch.setattr(mps.database, "connect", fake_db.connect)

    user_id = uuid4()
    admin_id = uuid4()

    # Regular user sees built-in providers stripped of config fields.
    user_list = mps.list_providers(user_id, "USER")
    assert len(user_list) == 2
    for item in user_list:
        assert item["provider_type"] == "built-in"
        assert item["can_edit"] is False
        assert item["can_delete"] is False
        assert "base_url" not in item
        assert "api_key_hint" not in item

    # Regular user cannot edit or delete built-in.
    builtin_id = user_list[0]["id"]
    with pytest.raises(ForbiddenError):
        mps.update_provider(user_id, "USER", builtin_id, {"name": "hack"})
    with pytest.raises(ForbiddenError):
        mps.delete_provider(user_id, builtin_id)

    # Regular user CAN toggle built-in off for themselves without affecting admin.
    toggled = mps.toggle_provider(user_id, "USER", builtin_id, False)
    assert toggled["enabled"] is False
    admin_list = mps.list_providers(admin_id, "ADMIN")
    admin_builtin = next(p for p in admin_list if p["id"] == builtin_id)
    assert admin_builtin["enabled"] is True
    assert admin_builtin["can_edit"] is True
    assert admin_builtin["can_delete"] is False
    assert "sk-dashscope" not in admin_builtin["api_key_hint"]

    # Create partial draft custom provider.
    draft = mps.create_provider(user_id, category="video", name="MyRelay", base_url="", api_key="")
    assert draft["verified"] is False
    assert draft["enabled"] is False

    # Cannot enable unverified provider.
    with pytest.raises(ConflictError) as exc:
        mps.toggle_provider(user_id, "USER", draft["id"], True)
    assert exc.value.code == "PROVIDER_NOT_VERIFIED"

    # Test connectivity succeeds -> auto-selects first model & auto-enables.
    with patch.object(
        mps,
        "_probe_openai_models_endpoint",
        return_value=(["Qwen/Qwen2.5-VL-72B-Instruct", "openai/gpt-4o"], None),
    ):
        res = mps.test_provider(
            user_id,
            "USER",
            draft["id"],
            {"base_url": "https://relay.example.com/v1", "api_key": "sk-relay-abcdef1234"},
        )
    assert res["ok"] is True
    p = res["provider"]
    assert p["verified"] is True
    assert p["enabled"] is True
    assert p["selected_models"] == ["Qwen/Qwen2.5-VL-72B-Instruct"]
    assert p["api_key_hint"] == "sk-****1234"
    assert "abcdef" not in str(p)

    # Disable then re-enable WITHOUT re-testing.
    off = mps.toggle_provider(user_id, "USER", draft["id"], False)
    assert off["enabled"] is False
    assert off["verified"] is True
    on_again = mps.toggle_provider(user_id, "USER", draft["id"], True)
    assert on_again["enabled"] is True

    # Renaming does NOT reset verified status.
    renamed = mps.update_provider(user_id, "USER", draft["id"], {"name": "MyRelay2"})
    assert renamed["verified"] is True
    assert renamed["enabled"] is True

    # Changing API URL DOES reset verified & enabled.
    changed_url = mps.update_provider(user_id, "USER", draft["id"], {"base_url": "https://other.example.com/v1"})
    assert changed_url["verified"] is False
    assert changed_url["enabled"] is False

    # Fallback probe when /models returns 404 and user supplied manual model ID.
    mps.update_provider(user_id, "USER", draft["id"], {"selected_models": ["custom/vision-1"]})
    with patch.object(mps, "_probe_openai_models_endpoint", return_value=([], 404)), \
         patch.object(mps, "_probe_video_completion_fallback", return_value=None) as probe_mock:
        fallback_res = mps.test_provider(user_id, "USER", draft["id"], None)
    assert fallback_res["ok"] is True
    assert probe_mock.called
    assert fallback_res["provider"]["enabled"] is True
    assert fallback_res["provider"]["verified"] is True


def test_asr_provider_empty_draft_and_smart_model_discovery(monkeypatch):
    _reset_settings_env(monkeypatch, ALLOW_PRIVATE_MODEL_URLS="true")
    fake_db = _FakeDB()
    monkeypatch.setattr(mps.database, "connect", fake_db.connect)
    user_id = uuid4()

    # 1. Custom dashscope_filetrans ASR starts empty (no pre-populated built-in models).
    ds_draft = mps.create_provider(
        user_id,
        category="asr",
        name="CustomDS",
        protocol="dashscope_filetrans",
        base_url="https://maas.example.com/compatible-mode/v1",
        api_key="sk-ds-test-1234",
    )
    assert ds_draft["discovered_models"] == []
    assert ds_draft["selected_models"] == []

    # 2. Testing DashScope ASR merges predefined models + ASR-keyword hits from /models (excludes chat models).
    with patch.object(mps, "_probe_dashscope_asr", return_value=["qwen-audio-3.1-asr-flash-filetrans", "fun-asr"]), \
         patch.object(mps, "_probe_openai_models_endpoint", return_value=(["glm-5.4", "paraformer-v2", "FunAudioLLM/SenseVoiceSmall", "qwen3.8-flash"], None)):
        ds_res = mps.test_provider(user_id, "USER", ds_draft["id"], None)
    assert ds_res["ok"] is True
    ds_models = ds_res["provider"]["discovered_models"]
    assert "qwen-audio-3.1-asr-flash-filetrans" in ds_models
    assert "fun-asr" in ds_models
    assert "paraformer-v2" in ds_models
    assert "FunAudioLLM/SenseVoiceSmall" in ds_models
    assert "glm-5.4" not in ds_models
    assert "qwen3.8-flash" not in ds_models

    # 3. OpenAI-compatible ASR filters to speech keywords when >= 1 matches.
    oa_draft = mps.create_provider(
        user_id,
        category="asr",
        name="OpenAIASR",
        protocol="openai_compat",
        base_url="https://api.example.com/v1",
        api_key="sk-oa-test-5678",
    )
    assert oa_draft["discovered_models"] == []
    with patch.object(mps, "_probe_openai_models_endpoint", return_value=(["gpt-4o", "whisper-1", "gpt-4o-transcribe"], None)):
        oa_res = mps.test_provider(user_id, "USER", oa_draft["id"], None)
    assert oa_res["ok"] is True
    assert oa_res["provider"]["discovered_models"] == ["whisper-1", "gpt-4o-transcribe"]

    # 4. OpenAI-compatible ASR falls back to all models when 0 match speech keywords.
    oa_fb = mps.create_provider(
        user_id,
        category="asr",
        name="PrivateASR",
        protocol="openai_compat",
        base_url="https://private.example.com/v1",
        api_key="sk-pv-test-9999",
    )
    with patch.object(mps, "_probe_openai_models_endpoint", return_value=(["custom-voice-v1", "my-model-2"], None)):
        fb_res = mps.test_provider(user_id, "USER", oa_fb["id"], None)
    assert fb_res["ok"] is True
    assert fb_res["provider"]["discovered_models"] == ["custom-voice-v1", "my-model-2"]
