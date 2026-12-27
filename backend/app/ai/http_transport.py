"""Provider-neutral httpx transport, SSRF URL checks, SSE streaming, and usage helpers."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import time
from urllib.parse import urlsplit

import httpx

from app.ai.contracts import AdapterError, MODEL_ID_PATTERN, TokenUsage, validate_usage
from app.ai.prompts import VALID_LANGUAGES, VALID_NOTE_STYLES
from app.ai.result_contract import OutputError, sanitize_note_markdown
from app.core.config import get_settings

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_STREAM_BYTES = 8 * 1024 * 1024


class RequestTransportTimeout(AdapterError):
    def __init__(self):
        super().__init__("timeout")


class ProviderStatus(AdapterError):
    def __init__(self, status: int):
        self.definitive = 400 <= status < 500 and status != 408
        super().__init__(classify_http_status(status))


def parse_base_url(base_url: str) -> tuple[str, str, int | None, str]:
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("Invalid base URL")
    try:
        parsed = urlsplit(base_url.strip())
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid base URL") from None
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Invalid base URL")
    return parsed.scheme, parsed.hostname, port, parsed.path.rstrip("/")


def format_base_url(scheme: str, host: str, port: int | None, base_path: str) -> str:
    formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    port_part = f":{port}" if port is not None else ""
    return f"{scheme}://{formatted_host}{port_part}{base_path}"


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_disallowed_ip(ip_obj.ipv4_mapped)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_outbound_url(base_url: str, *, allow_private: bool | None = None) -> tuple[str, str, int | None, str]:
    """Validate base URL syntax and reject private/loopback/reserved targets unless explicitly allowed."""
    scheme, host, port, base_path = parse_base_url(base_url)
    effective_allow_private = get_settings().allow_private_model_urls if allow_private is None else allow_private
    if effective_allow_private:
        return scheme, host, port, base_path

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None
    if ip_literal is not None:
        if _is_disallowed_ip(ip_literal):
            raise ValueError("Private or loopback API addresses are not allowed")
        return scheme, host, port, base_path

    if host.lower() in ("localhost", "localhost.localdomain"):
        raise ValueError("Private or loopback API addresses are not allowed")

    lookup_port = port if port is not None else (443 if scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, lookup_port, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("Unable to resolve API hostname") from None
    if not infos:
        raise ValueError("Unable to resolve API hostname")
    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(addr)
        except ValueError:
            raise ValueError("Invalid resolved IP address") from None
        if _is_disallowed_ip(ip_obj):
            raise ValueError("API hostname resolves to a private or loopback address")
    return scheme, host, port, base_path


def encode_json_payload(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def summary_max_tokens(duration_seconds: float) -> int:
    if duration_seconds < 900:
        return 32768
    if duration_seconds < 3600:
        return 49152
    return 65536


def valid_identifier(value) -> str:
    if not isinstance(value, str) or not MODEL_ID_PATTERN.fullmatch(value):
        raise AdapterError("invalid_response")
    return value


def classify_http_status(status: int, *, timeout_on_504: bool = False, client_error_kind: str = "invalid_response") -> str:
    if status in (401, 403):
        return "auth"
    if status == 429:
        return "rate_limit"
    if status == 408 or (timeout_on_504 and status == 504):
        return "timeout"
    if 400 <= status < 500:
        return client_error_kind
    return "unavailable"


def parse_token_usage(usage_dict) -> TokenUsage:
    """Best-effort token usage extraction; never rejects missing or partial usage payloads."""
    if not isinstance(usage_dict, dict):
        return TokenUsage()
    details = usage_dict.get("prompt_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    raw = (usage_dict.get("prompt_tokens"), usage_dict.get("completion_tokens"), cached)

    def valid(value):
        return type(value) is int and 0 <= value <= 9223372036854775807

    inputs, outputs, cached_val = (value if valid(value) else None for value in raw)
    if cached_val is not None and (inputs is None or cached_val > inputs):
        cached_val = None
    counts = TokenUsage(inputs, outputs, cached_val)
    try:
        return validate_usage(counts)
    except AdapterError:
        return TokenUsage()


def _read_bounded_bytes(response: httpx.Response, checkpoint, *, max_bytes: int) -> bytes:
    data = bytearray()
    for chunk in response.iter_bytes(chunk_size=65536):
        checkpoint()
        if not chunk:
            continue
        data.extend(chunk)
        if len(data) > max_bytes:
            raise AdapterError("invalid_response")
    checkpoint()
    return bytes(data)


def request_json(
    url: str,
    method: str,
    *,
    headers: dict[str, str] | None = None,
    json_body=None,
    content: bytes | None = None,
    data: dict | None = None,
    files=None,
    checkpoint=None,
    timeout: float = 30.0,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> dict:
    """Execute a bounded JSON HTTP request via httpx with cooperative checkpointing and no redirects."""
    check = checkpoint or (lambda: True)
    check()
    httpx_timeout = httpx.Timeout(timeout, connect=min(10.0, timeout))
    try:
        with httpx.Client(timeout=httpx_timeout, follow_redirects=False) as client:
            with client.stream(
                method,
                url,
                headers=headers,
                json=json_body,
                content=content,
                data=data,
                files=files,
            ) as response:
                if not 200 <= response.status_code < 300:
                    raise ProviderStatus(response.status_code)
                raw = _read_bounded_bytes(response, check, max_bytes=max_bytes)
    except ProviderStatus:
        raise
    except AdapterError:
        raise
    except httpx.TimeoutException:
        raise RequestTransportTimeout() from None
    except httpx.HTTPError:
        raise AdapterError("unavailable") from None

    try:
        payload = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError):
        raise AdapterError("invalid_response") from None
    if not isinstance(payload, dict):
        raise AdapterError("invalid_response")
    return payload


def _parse_sse_lines(response: httpx.Response, checkpoint, deadline: float) -> dict:
    reply: dict = {}
    text_parts: list[str] = []
    finish_reason: str | None = None
    received = 0
    text_bytes = 0
    saw_done = False

    for line in response.iter_lines():
        checkpoint()
        if time.monotonic() >= deadline:
            raise AdapterError("timeout")
        if line is None:
            continue
        received += len(line.encode("utf-8", errors="ignore")) + 1
        if received > MAX_STREAM_BYTES:
            raise AdapterError("invalid_response")
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data:
            continue
        if data == "[DONE]":
            saw_done = True
            break
        try:
            event = json.loads(data)
        except (ValueError, RecursionError):
            raise AdapterError("invalid_response") from None
        if not isinstance(event, dict):
            continue
        if event.get("error"):
            raise AdapterError("unavailable")
        for key in ("id", "model"):
            if event.get(key) is not None and isinstance(event.get(key), str):
                reply.setdefault(key, event[key])
        if event.get("usage") is not None:
            reply["usage"] = event["usage"]
        choices = event.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") or choice.get("message") or {}
        if isinstance(delta, dict):
            fragment = delta.get("content")
            if isinstance(fragment, str):
                text_bytes += len(fragment.encode("utf-8"))
                if text_bytes > MAX_RESPONSE_BYTES:
                    raise AdapterError("invalid_response")
                text_parts.append(fragment)
        if choice.get("finish_reason") is not None:
            finish_reason = str(choice["finish_reason"])

    content = "".join(text_parts)
    if not saw_done and not content.strip():
        raise AdapterError("unavailable")
    reply["choices"] = [{"finish_reason": finish_reason, "message": {"content": content}}]
    return reply


def stream_chat_completion(
    url: str,
    *,
    headers: dict[str, str],
    payload: bytes,
    checkpoint,
    deadline: float,
) -> dict:
    """POST a chat completion request via httpx, supporting both SSE streams and JSON fallback."""
    checkpoint()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise AdapterError("timeout")
    connect_timeout = min(15.0, remaining)
    read_timeout = min(max(remaining, 1.0), 300.0)
    timeout = httpx.Timeout(connect=connect_timeout, read=read_timeout, write=min(remaining, 120.0), pool=connect_timeout)

    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            with client.stream("POST", url, headers=headers, content=payload) as response:
                if not 200 <= response.status_code < 300:
                    raise ProviderStatus(response.status_code)
                media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if media_type == "text/event-stream":
                    return _parse_sse_lines(response, checkpoint, deadline)
                raw = _read_bounded_bytes(response, checkpoint, max_bytes=MAX_RESPONSE_BYTES)
                try:
                    data = json.loads(raw)
                except (UnicodeError, ValueError, RecursionError):
                    raise AdapterError("invalid_response") from None
                if not isinstance(data, dict):
                    raise AdapterError("invalid_response")
                return data
    except ProviderStatus:
        raise
    except AdapterError:
        raise
    except httpx.TimeoutException:
        raise AdapterError("timeout") from None
    except httpx.HTTPError:
        raise AdapterError("unavailable") from None


def validate_markdown_note(raw_content: str, language: str, note_style: str = "detailed") -> dict:
    if language not in VALID_LANGUAGES or note_style not in VALID_NOTE_STYLES:
        raise AdapterError("input")
    try:
        markdown = sanitize_note_markdown(raw_content)
    except OutputError:
        raise AdapterError("invalid_response") from None
    return {
        "language": language,
        "note_style": note_style,
        "markdown": markdown,
    }
