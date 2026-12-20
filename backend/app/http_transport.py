"""Provider-neutral HTTP/HTTPS, SSE streaming, URL parsing, token usage, and response helpers."""

from concurrent.futures import Future, wait
from contextlib import contextmanager, suppress
import http.client
import json
import re
import socket
from threading import Event, Thread
import time
from urllib.parse import urlsplit

from app.model_adapter import AdapterError, TokenUsage, validate_usage
from app.result_contract import (
    OutputError,
    parse_json_candidate,
    sanitize_note_markdown,
    validate_output,
)

ID_PATTERN = r"[A-Za-z0-9_.:-]{1,128}"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
# Stream framing repeats metadata even for events containing a single token.
MAX_STREAM_BYTES = 8 * 1024 * 1024
SUMMARY_CHECK_INTERVAL = 1


class RequestTransportTimeout(AdapterError):
    def __init__(self):
        super().__init__("timeout")


class ProviderStatus(AdapterError):
    def __init__(self, status: int):
        self.definitive = 400 <= status < 500 and status != 408
        super().__init__(classify_http_status(status))


def parse_base_url(base_url: str) -> tuple[str, str, int | None, str]:
    """Parse and validate an HTTP(S) base URL into (scheme, host, port, base_path)."""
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


def open_connection(scheme: str, host: str, port: int | None, *, timeout: float = 8):
    """Open an HTTP or HTTPS connection matching the parsed scheme and port."""
    if scheme == "https":
        if port is None:
            return http.client.HTTPSConnection(host, timeout=timeout)
        return http.client.HTTPSConnection(host, port=port, timeout=timeout)
    if scheme == "http":
        if port is None:
            return http.client.HTTPConnection(host, timeout=timeout)
        return http.client.HTTPConnection(host, port=port, timeout=timeout)
    raise ValueError(f"Unsupported URL scheme: {scheme!r}")


def encode_json_payload(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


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


def classify_http_status(
    status: int,
    *,
    timeout_on_504: bool = False,
    client_error_kind: str = "invalid_response",
) -> str:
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
                    sock.shutdown(socket.SHUT_RDWR)
                return
            finished.wait(min(0.05, remaining))

    watcher = Thread(target=watch, name="http-stream-cancel", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        finished.set()
        watcher.join()


def _read_json(connection, checkpoint) -> dict:
    response = connection.getresponse()
    if not 200 <= response.status < 300:
        raise ProviderStatus(response.status)
    return read_bounded_json(response, checkpoint, max_bytes=MAX_RESPONSE_BYTES)


def _read_summary_stream(connection, reply: dict) -> dict:
    with connection.getresponse() as response:
        if not 200 <= response.status < 300:
            raise ProviderStatus(response.status)
        media_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        if media_type != "text/event-stream":
            raise AdapterError("invalid_response")

        text = []
        finish = None
        received = text_bytes = 0
        while True:
            limit = min(MAX_RESPONSE_BYTES, MAX_STREAM_BYTES - received)
            line = response.readline(limit + 1)
            if not line:
                raise AdapterError("unavailable")
            if len(line) > limit:
                raise AdapterError("invalid_response")
            received += len(line)
            if not line.endswith(b"\n"):
                raise AdapterError("unavailable")
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                if finish is None:
                    raise AdapterError("invalid_response")
                reply["choices"] = [{"finish_reason": finish, "message": {"content": "".join(text)}}]
                return reply
            try:
                event = json.loads(data)
                if not isinstance(event, dict):
                    raise ValueError()
                if event.get("error"):
                    raise AdapterError("unavailable")
                for key in ("id", "model"):
                    if event.get(key) is not None:
                        reply.setdefault(key, event[key])
                if event.get("usage") is not None:
                    reply["usage"] = event["usage"]
                choices = event["choices"]
                if choices == []:
                    continue
                choice, = choices
                if finish is not None or choice.get("index", 0) != 0:
                    raise ValueError()
                delta = choice.get("delta") or {}
                if delta.get("tool_calls"):
                    raise ValueError()
                fragment = delta.get("content")
                if fragment is not None:
                    if not isinstance(fragment, str):
                        raise ValueError()
                    text_bytes += len(fragment.encode())
                    if text_bytes > MAX_RESPONSE_BYTES:
                        raise ValueError()
                    text.append(fragment)
                finish = choice.get("finish_reason")
            except (UnicodeError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
                raise AdapterError("invalid_response") from None


def _summary_reply(connection, deadline: float, checkpoint) -> dict:
    # Keep the socket even when HTTPConnection detaches it for a close-delimited body.
    sock = connection.sock
    remaining = deadline - time.monotonic()
    checkpoint()
    if remaining <= 0:
        raise AdapterError("timeout")
    sock.settimeout(remaining)
    reply = Future()
    progress = {}

    def read():
        try:
            reply.set_result(_read_summary_stream(connection, progress))
        except Exception as error:
            reply.set_exception(error)

    # Only network reads run here. The owning Worker keeps checking its lease.
    Thread(target=read, daemon=True).start()
    try:
        while True:
            checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AdapterError("timeout")
            if wait((reply,), timeout=min(SUMMARY_CHECK_INTERVAL, remaining)).done:
                checkpoint()
                if time.monotonic() >= deadline:
                    raise AdapterError("timeout")
                return reply.result()
    except ProviderStatus:
        raise
    except (AdapterError, TimeoutError, OSError, http.client.HTTPException) as error:
        kind = error.kind if isinstance(error, AdapterError) else "timeout" if isinstance(error, TimeoutError) else "unavailable"
        identifier = progress.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(ID_PATTERN, identifier):
            identifier = None
        usage, _ = parse_token_usage(progress.get("usage"), strict=False)
        raise AdapterError(kind, request_id=identifier, usage=usage) from None
    finally:
        if not reply.done():
            # Interrupt the blocking reader without sending another request.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def json_request(
    host: str,
    method: str,
    path: str,
    headers: dict[str, str],
    body: bytes | None,
    checkpoint,
    *,
    scheme: str = "https",
    port: int | None = None,
    summary_deadline: float | None = None,
) -> dict:
    checkpoint()
    connection = open_connection(scheme, host, port, timeout=8)
    try:
        if summary_deadline is not None and isinstance(connection, http.client.HTTPConnection):
            remaining = summary_deadline - time.monotonic()
            if remaining <= 0:
                raise AdapterError("timeout")
            if connection.sock is None:
                connection.connect()
            write_timeout = min(remaining, max(8.0, 5.0 + (len(body) if body else 0) / (64 * 1024)))
            connection.sock.settimeout(write_timeout)
        connection.request(method, path, body=body, headers=headers)
        if summary_deadline is not None:
            return _summary_reply(connection, summary_deadline, checkpoint)
        return _read_json(connection, checkpoint)
    except TimeoutError:
        raise RequestTransportTimeout() from None
    except (OSError, http.client.HTTPException):
        raise AdapterError("unavailable") from None
    finally:
        connection.close()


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
