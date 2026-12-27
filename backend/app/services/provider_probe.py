"""HTTP connectivity probing and model discovery for configured providers (via httpx)."""

from __future__ import annotations

import io
import logging
import struct
from urllib.parse import urlencode
import wave

import httpx

from app.ai import http_transport
from app.ai.contracts import AdapterError, MODEL_ID_PATTERN
from app.ai.http_transport import (
    MAX_RESPONSE_BYTES,
    ProviderStatus,
    format_base_url,
    validate_outbound_url,
)

logger = logging.getLogger(__name__)

PROBE_TIMEOUT_SECONDS = 15.0
_ASR_MODEL_KEYWORDS = ("asr", "audio", "whisper", "transcribe", "paraformer", "sensevoice", "stt")


def filter_asr_models(models: list[str], *, fallback_all: bool = True) -> list[str]:
    """Filter model IDs by common ASR/speech keywords; optionally fall back to all if none match."""
    matched = [m for m in models if any(kw in m.lower() for kw in _ASR_MODEL_KEYWORDS)]
    if matched:
        return matched
    return list(models) if fallback_all else []


def clean_model_list(values) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        item = raw.strip()
        if item and MODEL_ID_PATTERN.fullmatch(item) and item not in out:
            out.append(item)
    return out


def _make_silent_wav_bytes(duration_seconds: float = 0.25, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    n_frames = max(1, int(sample_rate * duration_seconds))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<" + "h" * n_frames, *([0] * n_frames)))
    return buf.getvalue()


def safe_error_message(error: Exception) -> str:
    if isinstance(error, ProviderStatus):
        return f"上游服务返回错误（{error.kind}）"
    if isinstance(error, AdapterError):
        labels = {
            "auth": "认证失败，请检查 API Key 是否正确。",
            "rate_limit": "请求触发限流，请稍后再试。",
            "timeout": "连接超时，请检查 API 地址与网络。",
            "unavailable": "无法连接目标服务，请检查 API 地址。",
            "invalid_response": "上游响应格式不符合预期。",
        }
        return labels.get(error.kind, f"连通测试失败（{error.kind}）。")
    if isinstance(error, ValueError):
        msg = str(error)
        if "private" in msg.lower() or "loopback" in msg.lower():
            return "不允许访问内网或回环地址（如需接入本地模型，请开启 ALLOW_PRIVATE_MODEL_URLS=true）。"
        if "resolve" in msg.lower():
            return "无法解析 API 地址域名，请检查地址是否正确。"
        if "base url" in msg.lower():
            return "API 地址格式无效，需以 http:// 或 https:// 开头且不含查询参数。"
        return msg[:200]
    return "连通测试失败，请检查配置后重试。"


def _probe_dashscope_asr(root_url: str, api_key: str, probe_model: str) -> None:
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    url = f"{root_url}/api/v1/uploads?" + urlencode({"action": "getPolicy", "model": probe_model})
    http_transport.request_json(url, "GET", headers=headers, timeout=PROBE_TIMEOUT_SECONDS)


def _probe_openai_models_endpoint(api_base: str, api_key: str) -> tuple[list[str], int | None]:
    url = f"{api_base}/models"
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    timeout = httpx.Timeout(PROBE_TIMEOUT_SECONDS, connect=10.0)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
            if response.status_code in (403, 404, 405):
                return [], response.status_code
            if not 200 <= response.status_code < 300:
                raise ProviderStatus(response.status_code)
            if len(response.content) > MAX_RESPONSE_BYTES:
                return [], response.status_code
            try:
                payload = response.json()
            except ValueError:
                return [], response.status_code
    except httpx.TimeoutException:
        raise AdapterError("timeout") from None
    except httpx.HTTPError:
        raise AdapterError("unavailable") from None

    if not isinstance(payload, dict):
        return [], None
    data = payload.get("data")
    models: list[str] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(item["id"].strip())
            elif isinstance(item, str):
                models.append(item.strip())
    return models, None


def _probe_video_completion_fallback(api_base: str, api_key: str, model_id: str) -> None:
    url = f"{api_base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    }
    http_transport.request_json(url, "POST", headers=headers, json_body=body, timeout=PROBE_TIMEOUT_SECONDS)


def _probe_asr_transcription_fallback(api_base: str, api_key: str, model_id: str) -> None:
    url = f"{api_base}/audio/transcriptions"
    wav_bytes = _make_silent_wav_bytes()
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    timeout = httpx.Timeout(PROBE_TIMEOUT_SECONDS, connect=10.0)
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.post(
                url,
                headers=headers,
                data={"model": model_id, "response_format": "json"},
                files={"file": ("probe.wav", wav_bytes, "audio/wav")},
            )
            if not 200 <= response.status_code < 300:
                raise ProviderStatus(response.status_code)
    except httpx.TimeoutException:
        raise AdapterError("timeout") from None
    except httpx.HTTPError:
        raise AdapterError("unavailable") from None


def probe_provider(
    *,
    category: str,
    protocol: str,
    base_url: str,
    api_key: str,
    existing_discovered: list[str],
    existing_selected: list[str],
) -> tuple[list[str], str | None]:
    """Probe provider connectivity and discover available model IDs.

    Returns (discovered_models, error_message_or_none).
    """
    discovered = list(existing_discovered)
    if not api_key:
        return discovered, "请先填写 API Key。"
    if not base_url:
        return discovered, "请先填写 API 地址。"

    try:
        scheme, host, port, base_path = validate_outbound_url(base_url, allow_private=None)
        root_url = format_base_url(scheme, host, port, "")
        api_base = format_base_url(scheme, host, port, base_path)

        if protocol == "dashscope_filetrans":
            candidates = existing_selected or existing_discovered
            if not candidates:
                raise ValueError("DashScope FileTrans 协议请先手动添加至少一个 ASR 模型 ID 后再测试。")
            _probe_dashscope_asr(root_url, api_key, candidates[0])
            try:
                api_models, _ = _probe_openai_models_endpoint(api_base, api_key)
                for m in filter_asr_models(clean_model_list(api_models), fallback_all=False):
                    if m not in discovered:
                        discovered.append(m)
            except Exception:
                logger.debug("Optional /models discovery skipped for dashscope_filetrans provider")
        else:
            found, fallback_status = _probe_openai_models_endpoint(api_base, api_key)
            clean_found = clean_model_list(found)
            if category == "asr" and clean_found:
                clean_found = filter_asr_models(clean_found, fallback_all=True)
            if clean_found:
                for m in clean_found:
                    if m not in discovered:
                        discovered.append(m)
            elif fallback_status is not None or not found:
                manual_candidates = existing_selected or existing_discovered
                if manual_candidates:
                    if category == "video":
                        _probe_video_completion_fallback(api_base, api_key, manual_candidates[0])
                    else:
                        _probe_asr_transcription_fallback(api_base, api_key, manual_candidates[0])
                elif fallback_status is not None:
                    raise ValueError("该接口不支持自动拉取模型列表，请先手动添加至少一个模型 ID 后再测试。")
                else:
                    raise ValueError("未读取到可用模型，请手动添加模型 ID 后再测试。")
        return discovered, None
    except Exception as exc:
        return discovered, safe_error_message(exc)
