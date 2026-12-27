"""Unit tests for AI contracts, httpx SSE compatibility, lenient visual facts, and ASR."""

import base64
from datetime import datetime, timedelta, timezone
import json
import threading
import time

import httpx
import pytest

from app.ai import contracts, http_transport, result_contract, visual_batch
from app.ai.asr import dashscope as asr_dashscope, temp_upload
from app.ai.models.openai_compat import OpenAICompatibleModelAdapter, _parse_visual_facts


def test_markdown_sanitizer_strips_outer_fence_and_html():
    raw = "```markdown\n# Title\n\n<script>alert(1)</script> safe **bold**\n\n- [bad](javascript:alert(1))\n- [ok](https://example.com)\n```"
    cleaned = result_contract.sanitize_note_markdown(raw)
    assert cleaned.startswith("# Title")
    assert "<script>" not in cleaned
    assert "&lt;script>" in cleaned
    assert "javascript:" not in cleaned
    assert "https://example.com" in cleaned


def test_validate_response_allows_slash_model_ids():
    resp = contracts.ModelResponse(
        candidate={"language": "en", "note_style": "detailed", "markdown": "# OK"},
        request_id="req-123",
        usage=contracts.TokenUsage(),
        model_version="Qwen/Qwen2.5-VL-72B-Instruct",
    )
    assert contracts.validate_response(resp, 60.0) is resp


def test_openai_compat_accepts_sse_without_usage(monkeypatch):
    def fake_stream(_url, *, headers, payload, checkpoint, deadline):
        return {
            "id": "chatcmpl-no-usage",
            "model": "Qwen/Qwen2.5-VL-72B-Instruct",
            "choices": [{"finish_reason": None, "message": {"content": "# Hello\n\nValid note."}}],
        }

    monkeypatch.setattr(http_transport, "stream_chat_completion", fake_stream)
    adapter = OpenAICompatibleModelAdapter(
        "sk-test",
        model_version="Qwen/Qwen2.5-VL-72B-Instruct",
        base_url="https://api.example.com/v1",
    )
    req = contracts.ModelRequest(
        duration_seconds=30.0,
        frames=(),
        transcript=(contracts.TranscriptSegment(0.0, 10.0, "hello world"),),
        language="en",
    )
    resp = adapter.analyze(req)
    assert resp.model_version == "Qwen/Qwen2.5-VL-72B-Instruct"
    assert resp.usage.input_tokens is None
    assert "# Hello" in resp.candidate["markdown"]


def test_visual_facts_lenient_json_and_plaintext_fallback():
    req = contracts.ModelRequest(
        duration_seconds=60.0,
        frames=(contracts.VisualEvidence(0.0, b"img", sampled_seconds=(0.0, 6.0, 12.0)),),
        language="en",
        visual_facts_only=True,
    )
    # Lenient JSON with missing source and extra keys still parses cleanly.
    facts = _parse_visual_facts(
        'Here is the output:\n{"facts": [{"cell_id": 2, "text": "Slide shows equation", "extra": 1}]}',
        req,
    )
    assert len(facts) == 1
    assert facts[0]["timestamp_seconds"] == 6.0
    assert facts[0]["source"] == "visual"

    # Plain-text bullets fall back gracefully instead of failing.
    plain = _parse_visual_facts("- Shows architecture diagram\n- Terminal runs docker compose up", req)
    assert len(plain) == 2
    assert "architecture diagram" in plain[0]["text"]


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
        base_url="https://api.example.com/v1",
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
                f"req-{int(stamp)}",
                contracts.TokenUsage(10, 5, 0),
                "test-model",
                visual_facts=({"timestamp_seconds": stamp, "source": "visual", "text": f"fact at {stamp}"},),
            )
        assert len(batch.batch_summaries) == 4
        return contracts.ModelResponse(
            {"language": "en", "note_style": "detailed", "markdown": "# Final\n\nAll batches merged."},
            "req-synth",
            contracts.TokenUsage(50, 20, 0),
            "test-model",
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


def test_dashscope_result_location_validation():
    cross_model = (
        "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
        "/prod/fun-asr/20261220/20%3A42/4ec31846-c58d-4dde-b167-7070e7558e42.json?Expires=123&Signature=abc"
    )
    host, path = asr_dashscope.result_location(cross_model)
    assert host == "dashscope-result-bj.oss-cn-beijing.aliyuncs.com"
    assert path.startswith("/prod/fun-asr/")

    for bad in (
        cross_model.replace("https://", "http://"),
        "https://evil.example.com/prod/fun-asr/20261220/20%3A42/abc.json?Expires=1",
        "https://dashscope-result-bj.oss-cn-beijing.aliyuncs.com/prod/../etc/passwd.json?Expires=1",
    ):
        with pytest.raises(contracts.AdapterError):
            asr_dashscope.result_location(bad)


def test_dashscope_asr_requires_explicit_base_url():
    with pytest.raises(ValueError):
        asr_dashscope.DashScopeFileTransAsrAdapter("sk-test", model_version="fun-asr", base_url="")
    adapter = asr_dashscope.DashScopeFileTransAsrAdapter(
        "sk-test",
        model_version="fun-asr",
        base_url="https://custom.dashscope.example/compatible-mode/v1",
    )
    assert adapter._root_url == "https://custom.dashscope.example"


def test_temp_upload_retries_once_on_transient_timeout(tmp_path, monkeypatch):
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

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def post(self, *_args, **_kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise httpx.ReadTimeout("simulated timeout")
            return httpx.Response(200)

    monkeypatch.setattr(temp_upload.httpx, "Client", FakeClient)
    oss_url = temp_upload.upload_audio(audio_file, fake_get_policy, lambda: True)
    assert oss_url.startswith("oss://dashscope-instant/test/dir/")
    assert calls["count"] == 2
