"""Unit tests for AI contracts, Markdown sanitizer, registries, and concurrent visual batching."""

import threading
import time

import pytest

from app.ai import contracts, result_contract, visual_batch
from app.ai.asr import base as asr_base, dashscope as asr_dashscope, temp_upload
from app.ai.models import offline, registry as model_registry
from app.ai.models.openai_compat import OpenAICompatibleModelAdapter
from app.core.config import get_settings, reset_settings_cache


def test_markdown_sanitizer_strips_outer_fence_and_html():
    raw = "```markdown\n# Title\n\n<script>alert(1)</script> safe **bold**\n\n- [bad](javascript:alert(1))\n- [ok](https://example.com)\n```"
    cleaned = result_contract.sanitize_note_markdown(raw)
    assert cleaned.startswith("# Title")
    assert "<script>" not in cleaned
    assert "&lt;script>" in cleaned
    assert "javascript:" not in cleaned
    assert "https://example.com" in cleaned


def test_offline_adapter_returns_valid_v2_markdown():
    adapter = offline.FakeModelAdapter()
    req = contracts.ModelRequest(
        duration_seconds=10.0,
        frames=(contracts.VisualEvidence(0.0, b"\xff\xd8\xff\xe0test"),),
        language="zh",
        note_style="tutorial",
    )
    resp = adapter.analyze(req)
    assert resp.model_version.startswith("offline-fake-")
    assert resp.candidate["language"] == "zh"
    assert resp.candidate["note_style"] == "tutorial"
    assert "# OFFLINE TEST" in resp.candidate["markdown"]


def test_registries_return_defaults():
    assert model_registry.default_model_id() == model_registry.QWEN_MODEL
    assert model_registry.QWEN_MODEL in model_registry.available_models()
    assert asr_base.default_asr_model_id() == asr_base.DEFAULT_ASR_MODEL
    assert len(asr_base.available_asr_models()) >= 1


def test_concurrent_visual_batching_runs_in_parallel():
    frames = tuple(
        contracts.VisualEvidence(float(i * 10), b"x" * 1024, sampled_seconds=(float(i * 10),))
        for i in range(4)
    )
    req = contracts.ModelRequest(
        duration_seconds=40.0,
        frames=frames,
        language="en",
        note_style="detailed",
        timeout_seconds=60.0,
    )
    adapter = OpenAICompatibleModelAdapter(
        "test-key",
        model_version="test-model",
        max_summary_images=1,
        supports_visual_facts=True,
    )

    lock = threading.Lock()
    active = 0
    max_active = 0
    saved_batches: list[int] = []

    def invoke(batch, _deadline):
        nonlocal active, max_active
        if batch.visual_facts_only:
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.08)
            with lock:
                active -= 1
            stamp = batch.frames[0].sampled_seconds[0]
            return contracts.ModelResponse(
                {},
                (),
                f"req-{int(stamp)}",
                contracts.TokenUsage(10, 5, 0),
                "test-model",
                "openai-compat-v1",
                visual_facts=({"timestamp_seconds": stamp, "source": "visual", "text": f"fact at {stamp}"},),
            )
        assert len(batch.batch_summaries) == 4
        return contracts.ModelResponse(
            {"language": "en", "note_style": "detailed", "markdown": "# Final\n\nAll batches merged."},
            (),
            "req-synth",
            contracts.TokenUsage(50, 20, 0),
            "test-model",
            "openai-compat-v1",
        )

    resp = visual_batch.summarize_visual(
        req,
        adapter,
        invoke,
        lambda: True,
        deadline=time.monotonic() + 30.0,
        on_batch_complete=lambda _key, num, _entry: saved_batches.append(num),
        max_concurrency=4,
    )
    assert max_active >= 2
    assert sorted(saved_batches) == [1, 2, 3, 4]
    assert resp.usage.input_tokens == 90
    assert resp.usage.output_tokens == 40
    assert "# Final" in resp.candidate["markdown"]


def test_openai_compat_rejects_invalid_base_url():
    with pytest.raises(ValueError):
        OpenAICompatibleModelAdapter("key", model_version="m", base_url="ftp://invalid")


def test_dashscope_result_location_accepts_cross_model_archive_and_rejects_unsafe():
    cross_model = (
        "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
        "/prod/fun-asr/20261220/20%3A42/4ec31846-c58d-4dde-b167-7070e7558e42.json?Expires=123&Signature=abc"
    )
    host, path = asr_dashscope.result_location(cross_model, asr_model="qwen-audio-3.0-asr-flash-filetrans")
    assert host == "dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
    assert path.startswith("/prod/fun-asr/")

    pre_url = (
        "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
        "/pre/filetrans-abc123.json?Expires=123&Signature=abc"
    )
    assert asr_dashscope.result_location(pre_url)[0] == "dashscope-result-bj.oss-cn-beijing.aliyuncs.com"

    bad_urls = [
        cross_model.replace("https://", "http://"),
        "https://evil.example.com/prod/fun-asr/20261220/20%3A42/abc.json?Expires=1",
        "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/prod/../etc/passwd.json?Expires=1",
        "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/prod/fun-asr/20261220/20%3A42/abc.json",
        cross_model + "#frag",
    ]
    for bad in bad_urls:
        with pytest.raises(contracts.AdapterError) as exc_info:
            asr_dashscope.result_location(bad)
        assert exc_info.value.kind == "invalid_response"
        assert exc_info.value.diagnostic_reason == "asr_result_url"


def test_dashscope_asr_adapter_uses_configured_base_url_host(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://maas.qianwenaiapi.com/compatible-mode/v1")
    reset_settings_cache()
    adapter = asr_dashscope.DashScopeFileTransAsrAdapter("sk-test", model_version="fun-asr")
    assert adapter._host == "maas.qianwenaiapi.com"

    monkeypatch.setenv("DASHSCOPE_BASE_URL", "https://custom.dashscope.example/compatible-mode/v1")
    reset_settings_cache()
    adapter2 = asr_dashscope.DashScopeFileTransAsrAdapter("sk-test", model_version="fun-asr")
    assert adapter2._host == "custom.dashscope.example"
    reset_settings_cache()


def test_temp_upload_retries_once_on_transient_timeout(tmp_path, monkeypatch):
    import base64
    from datetime import datetime, timedelta, timezone
    import json

    audio_file = tmp_path / "audio.m4a"
    audio_file.write_bytes(b"fake-audio-bytes")

    expires = (datetime.now(timezone.utc) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    policy = base64.b64encode(
        json.dumps({"expiration": expires, "conditions": [["content-length-range", 0, 1024 * 1024]]}).encode()
    ).decode()

    def fake_get_policy(_check):
        return {
            "data": {
                "upload_host": "https://dashscope-file-mgr.oss-cn-beijing.aliyuncs.com",
                "upload_dir": "dashscope-instant/test/dir",
                "oss_access_key_id": "LTAI_test",
                "policy": policy,
                "signature": "sig_test",
                "x_oss_object_acl": "private",
                "x_oss_forbid_overwrite": "true",
                "max_file_size_mb": 100,
                "expire_in_seconds": 300,
            }
        }

    calls = {"count": 0}

    class FakeResp:
        status = 200

    class FakeConn:
        def __init__(self, _host, timeout=0):
            assert timeout == 30

        def request(self, *_args, **_kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise TimeoutError("simulated timeout")

        def getresponse(self):
            return FakeResp()

        def close(self):
            pass

    monkeypatch.setattr(temp_upload.http.client, "HTTPSConnection", FakeConn)
    oss_url = temp_upload.upload_audio(audio_file, fake_get_policy, lambda: True)
    assert oss_url.startswith("oss://dashscope-instant/test/dir/")
    assert calls["count"] == 2


def test_removed_model_list_env_vars_are_ignored(monkeypatch):
    for name, value in (
        ("QWEN_MODEL", "custom-qwen"),
        ("DEEPSEEK_ENABLED", "true"),
        ("DEEPSEEK_MODEL", "custom-deepseek"),
        ("QWEN_FLASH_ENABLED", "true"),
        ("QWEN_FLASH_MODEL", "custom-flash"),
        ("ASR_MODEL", "custom-asr"),
        ("AVAILABLE_ASR_MODELS", "custom-asr,other-asr"),
    ):
        monkeypatch.setenv(name, value)
    reset_settings_cache()
    try:
        settings = get_settings()
        for attr in (
            "qwen_model",
            "deepseek_enabled_raw",
            "deepseek_model",
            "qwen_flash_enabled_raw",
            "qwen_flash_model",
            "asr_model",
            "available_asr_models_raw",
        ):
            assert not hasattr(settings, attr)
        assert model_registry.qwen_model_id() == model_registry.QWEN_MODEL
        assert model_registry.qwen_flash_model_id() == model_registry.QWEN_FLASH_MODEL
        assert model_registry.deepseek_model_id() == model_registry.DEEPSEEK_MODEL
        assert asr_base.default_asr_model_id() == asr_base.DEFAULT_ASR_MODEL
        assert asr_base.available_asr_models() == [m[0] for m in asr_base.PREDEFINED_ASR_MODELS]
    finally:
        reset_settings_cache()
