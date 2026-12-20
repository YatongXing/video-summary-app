"""DashScope asynchronous file-transcription ASR adapter."""

from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlencode, urlsplit

from app.ai import http_transport
from app.ai.asr.base import ASR_MODEL_ID_PATTERN, DEFAULT_ASR_MODEL
from app.ai.asr.temp_upload import upload_audio
from app.ai.contracts import AdapterError, TranscriptSegment
from app.ai.http_transport import (
    ProviderStatus,
    RequestTransportTimeout,
    encode_json_payload,
    parse_base_url,
    valid_identifier,
)
from app.core.config import get_settings

logger = logging.getLogger(__name__)

DASHSCOPE_HOST = "maas.qianwenaiapi.com"
ASR_PATH = "/api/v1/services/audio/asr/transcription"
ASR_NO_WORDS = "ASR_RESPONSE_HAVE_NO_WORDS"
ASR_HTTP_TIMEOUT = 30.0
MAX_TRANSCRIPT_BYTES = 512 * 1024


def default_dashscope_host() -> str:
    try:
        _, host, _, _ = parse_base_url(get_settings().dashscope_base_url)
        return host
    except ValueError:
        return DASHSCOPE_HOST


def _is_transient_error(error: AdapterError) -> bool:
    return isinstance(error, RequestTransportTimeout) or (
        error.kind == "unavailable" and not getattr(error, "definitive", False)
    )


def _retry_transient(fn, checkpoint, *, attempts: int = 3):
    for attempt in range(attempts):
        try:
            return fn()
        except AdapterError as error:
            if not _is_transient_error(error) or attempt + 1 >= attempts:
                raise
            logger.warning("Retrying transient ASR HTTP error (attempt=%d/%d, kind=%s)", attempt + 1, attempts, error.kind)
            checkpoint()
            time.sleep(1.0 * (attempt + 1))


def result_location(url: str, asr_model: str = DEFAULT_ASR_MODEL) -> tuple[str, str]:
    del asr_model  # DashScope may archive results under a shared model directory (e.g. /prod/fun-asr/).
    if not isinstance(url, str):
        raise AdapterError("invalid_response", diagnostic_reason="asr_result_url")
    try:
        location = urlsplit(url)
    except ValueError:
        raise AdapterError("invalid_response", diagnostic_reason="asr_result_url") from None
    provider_path = re.fullmatch(
        r"/prod/[A-Za-z0-9_.-]{1,128}/[0-9]{8}/[0-9]{2}(?:%3[Aa]|:)[0-9]{2}/[A-Za-z0-9_-]+\.json",
        location.path,
    )
    if (
        location.scheme != "https"
        or not re.fullmatch(r"dashscope-result-[a-z0-9-]+\.oss-cn-[a-z0-9-]+\.aliyuncs\.com", location.netloc)
        or not (location.path.startswith("/pre/filetrans-") or provider_path)
        or not location.query
        or location.fragment
    ):
        raise AdapterError("invalid_response", diagnostic_reason="asr_result_url")
    return location.netloc, location.path + "?" + location.query


def _parse_transcript(document: dict, audio, duration: float) -> tuple[TranscriptSegment, ...]:
    tracks = document.get("transcripts")
    if not isinstance(tracks, list) or len(tracks) != 1 or not isinstance(tracks[0], dict):
        raise AdapterError("invalid_response", diagnostic_reason="asr_transcript_format")
    track = tracks[0]
    if type(track.get("channel_id")) is not int or track["channel_id"] != 0:
        raise AdapterError("invalid_response", diagnostic_reason="asr_transcript_format")
    sentences = track.get("sentences")
    if not isinstance(sentences, list):
        raise AdapterError("invalid_response", diagnostic_reason="asr_transcript_format")
    segments: list[TranscriptSegment] = []
    previous = -1
    for sentence in sentences:
        if not isinstance(sentence, dict):
            raise AdapterError("invalid_response", diagnostic_reason="asr_transcript_format")
        start, end, text = (sentence.get(k) for k in ("begin_time", "end_time", "text"))
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start <= end
            or start < previous
            or not isinstance(text, str)
            or not text.strip()
            or "\x00" in text
        ):
            raise AdapterError("invalid_response", diagnostic_reason="asr_transcript_format")
        first = audio.start_seconds + start / 1000.0
        last = audio.start_seconds + end / 1000.0
        limit = min(audio.end_seconds, duration)
        if first > limit + 0.05 or last > limit + 0.05:
            raise AdapterError("invalid_response", diagnostic_reason="asr_transcript_bounds")
        segments.append(TranscriptSegment(min(first, limit), min(last, limit), text.strip()))
        previous = start
    if len(encode_json_payload([[s.start_seconds, s.end_seconds, s.text] for s in segments])) > MAX_TRANSCRIPT_BYTES:
        raise AdapterError("evidence_budget")
    return tuple(segments)


def _has_no_words(reply: dict, output: dict) -> bool:
    results = output.get("results", [])
    if not isinstance(results, list) or any(
        not isinstance(result, dict) or result.get("subtask_status") != "FAILED" for result in results
    ):
        return False
    codes = [item.get("code") for item in (reply, output, *results) if item.get("code")]
    return bool(codes) and all(code == ASR_NO_WORDS for code in codes)


class DashScopeFileTransAsrAdapter:
    def __init__(
        self,
        api_key: str,
        *,
        model_version: str = DEFAULT_ASR_MODEL,
        host: str | None = None,
        base_url: str | None = None,
    ):
        if not isinstance(model_version, str) or not ASR_MODEL_ID_PATTERN.fullmatch(model_version):
            raise ValueError(f"Invalid ASR model ID: {model_version!r}")
        self.model_version = model_version
        self._scheme = "https"
        self._port: int | None = None
        if base_url:
            scheme, parsed_host, port, _ = parse_base_url(base_url)
            self._scheme = scheme
            self._host = parsed_host
            self._port = port
        else:
            self._host = host if host is not None else default_dashscope_host()
        self._headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}

    def _api(self, method: str, path: str, checkpoint, body=None, *, temporary_audio: bool = False):
        headers = self._headers
        if temporary_audio:
            headers = {**headers, "X-DashScope-Async": "enable", "X-DashScope-OssResourceResolve": "enable"}
        return http_transport.json_request(
            self._host,
            method,
            path,
            headers,
            None if body is None else encode_json_payload(body),
            checkpoint,
            scheme=self._scheme,
            port=self._port,
            timeout=ASR_HTTP_TIMEOUT,
        )

    def upload_audio(self, path, checkpoint) -> str:
        policy_path = "/api/v1/uploads?" + urlencode({"action": "getPolicy", "model": self.model_version})
        return upload_audio(
            path,
            lambda check: _retry_transient(lambda: self._api("GET", policy_path, check), check, attempts=3),
            checkpoint,
        )

    def transcribe(self, audio_url: str, audio, duration: float, checkpoint, phase) -> tuple[TranscriptSegment, ...]:
        phase("ASR_SUBMITTING")
        try:
            reply = _retry_transient(
                lambda: self._api(
                    "POST",
                    ASR_PATH,
                    checkpoint,
                    {
                        "model": self.model_version,
                        "input": {"file_urls": [audio_url]},
                        "parameters": {"channel_id": [0]},
                    },
                    temporary_audio=True,
                ),
                checkpoint,
                attempts=2,
            )
        except ProviderStatus as error:
            if error.definitive:
                phase("FINISHED")
            raise
        output = reply.get("output")
        if not isinstance(output, dict):
            raise AdapterError("invalid_response")
        job = valid_identifier(output.get("task_id"))
        phase("ASR_WAITING", job)
        endpoint = "/api/v1/tasks/" + job
        status = output.get("task_status")
        consecutive_transient = 0
        try:
            while True:
                try:
                    reply = self._api("GET", endpoint, checkpoint)
                except AdapterError as error:
                    transient = isinstance(error, RequestTransportTimeout) or (
                        error.kind == "unavailable" and not getattr(error, "definitive", False)
                    )
                    if not transient:
                        raise
                    consecutive_transient += 1
                    checkpoint()
                    if consecutive_transient >= 3:
                        raise
                    time.sleep(1)
                    continue
                consecutive_transient = 0
                output = reply.get("output")
                if not isinstance(output, dict) or output.get("task_id") != job:
                    raise AdapterError("invalid_response")
                status = output.get("task_status")
                if status not in ("PENDING", "RUNNING"):
                    break
                time.sleep(1)
            if status == "FAILED" and _has_no_words(reply, output):
                phase("ASR_COMPLETE")
                return ()
            if status in ("FAILED", "CANCELED", "CANCELLED"):
                phase("FINISHED")
                raise AdapterError("unavailable")
            if status != "SUCCEEDED":
                raise AdapterError("invalid_response")
            phase("ASR_COMPLETE")
            results = output.get("results")
            if (
                not isinstance(results, list)
                or len(results) != 1
                or not isinstance(results[0], dict)
                or results[0].get("subtask_status") != "SUCCEEDED"
            ):
                raise AdapterError("invalid_response")
            host, path = result_location(results[0].get("transcription_url"), asr_model=self.model_version)
            document = _retry_transient(
                lambda: http_transport.json_request(host, "GET", path, {}, None, checkpoint, timeout=ASR_HTTP_TIMEOUT),
                checkpoint,
                attempts=3,
            )
            return _parse_transcript(document, audio, duration)
        except Exception:
            if status == "PENDING":
                try:
                    self._api("POST", endpoint + "/cancel", lambda: True)
                except Exception:
                    pass
            raise
