"""Shared DashScope / Qianwen HTTPS, SSE cancellation, token budget, and result validation helpers."""

from contextlib import contextmanager, suppress
import http.client
import json
import re
from threading import Event, Thread
import time

from app.model_adapter import AdapterError, TokenUsage, validate_usage
from app.result_contract import (
    OutputError,
    parse_json_candidate,
    sanitize_note_markdown,
    validate_output,
)

DASHSCOPE_HOST = "maas.qianwenaiapi.com"
CHAT_COMPLETIONS_PATH = "/compatible-mode/v1/chat/completions"
ID_PATTERN = r"[A-Za-z0-9_.:-]{1,128}"


def summary_max_tokens(duration_seconds: float) -> int:
    """Three-tier output/thinking token budget by video duration."""
    if duration_seconds < 900:
        return 32768
    if duration_seconds < 3600:
        return 49152
    return 65536


def valid_identifier(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(ID_PATTERN, value):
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


def read_bounded_json(response, checkpoint, *, max_bytes: int) -> dict:
    """Read a bounded JSON object response while polling checkpoint."""
    data = bytearray()
    while True:
        checkpoint()
        chunk = response.read1(min(65536, max_bytes - len(data) + 1))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > max_bytes:
            raise AdapterError("invalid_response")
    checkpoint()
    try:
        payload = json.loads(data)
    except (UnicodeError, ValueError, RecursionError):
        raise AdapterError("invalid_response") from None
    if not isinstance(payload, dict):
        raise AdapterError("invalid_response")
    return payload


def parse_token_usage(usage_dict, *, strict: bool) -> tuple[TokenUsage, bool]:
    """Parse provider usage counts; strict mode requires prompt and completion tokens."""
    if not isinstance(usage_dict, dict):
        if strict:
            raise AdapterError("invalid_response")
        return TokenUsage(), False
    details = usage_dict.get("prompt_tokens_details")
    if strict:
        details = details or {}
        result = TokenUsage(usage_dict["prompt_tokens"], usage_dict["completion_tokens"], details.get("cached_tokens"))
        validate_usage(result)
        if result.input_tokens is None or result.output_tokens is None:
            raise AdapterError("invalid_response")
        if result.cached_tokens is not None and result.cached_tokens > result.input_tokens:
            raise AdapterError("invalid_response")
        return result, True
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    raw = (usage_dict.get("prompt_tokens"), usage_dict.get("completion_tokens"), cached)

    def valid(value):
        return type(value) is int and 0 <= value <= 9223372036854775807

    inputs, outputs, cached = (value if valid(value) else None for value in raw)
    if cached is not None and (inputs is None or cached > inputs):
        cached = None
    counts = TokenUsage(inputs, outputs, cached)
    complete = (
        inputs is not None
        and outputs is not None
        and (raw[2] is None or cached is not None)
        and (details is None or isinstance(details, dict))
    )
    return counts, complete


@contextmanager
def interrupt_socket_on_cancel_or_deadline(sock, cancelled, deadline):
    """Wake blocking socket I/O on cancellation or the absolute deadline."""
    if sock is None or cancelled is None:
        yield
        return
    finished = Event()

    def watch():
        while not finished.is_set():
            remaining = deadline - time.monotonic()
            if cancelled.is_set() or remaining <= 0:
                with suppress(OSError):
                    import socket

                    sock.shutdown(socket.SHUT_RDWR)
                return
            finished.wait(min(0.05, remaining))

    watcher = Thread(target=watch, name="dashscope-stream-cancel", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        finished.set()
        watcher.join()


def validate_bilingual_candidates(raw_content: str, duration: float, *, map_candidate=None, post_validate=None) -> dict:
    """Parse and validate {'zh', 'en'} model JSON candidates against result_contract."""
    localized = parse_json_candidate(raw_content)
    if not isinstance(localized, dict) or set(localized) != {"zh", "en"}:
        raise AdapterError("invalid_response")
    for language, candidate in localized.items():
        if not isinstance(candidate, dict):
            raise ValueError()
        if map_candidate is not None:
            map_candidate(candidate)
        validate_output(candidate, "video.mp4", duration, language)
        if post_validate is not None:
            post_validate(language, candidate)
    return localized


def validate_markdown_note(raw_content: str, language: str, note_style: str = "detailed") -> dict:
    """Validate and sanitize a single-language native Markdown note response."""
    from app.note_prompts import VALID_LANGUAGES, VALID_NOTE_STYLES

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
