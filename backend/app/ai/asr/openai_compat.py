"""OpenAI-compatible synchronous /audio/transcriptions ASR adapter (via httpx)."""

from __future__ import annotations

import logging
import math
from pathlib import Path
import subprocess
import tempfile

from app.ai import http_transport
from app.ai.contracts import AdapterError, MODEL_ID_PATTERN, TranscriptSegment
from app.ai.http_transport import (
    ProviderStatus,
    format_base_url,
    validate_outbound_url,
)
from app.core.config import get_settings

logger = logging.getLogger(__name__)

MAX_SINGLE_AUDIO_BYTES = 20 * 1024 * 1024  # Headroom below 25 MB limit.
MAX_CHUNK_DURATION_SECONDS = 900.0  # 15 minutes per chunk.
DEFAULT_ASR_TIMEOUT = 120.0
MAX_TRANSCRIPT_BYTES = 512 * 1024

_MIME_BY_EXT = {
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".webm": "audio/webm",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}


def parse_transcription_response(
    document: dict,
    *,
    chunk_offset: float,
    chunk_end: float,
    total_duration: float,
) -> list[TranscriptSegment]:
    """Parse verbose_json segments or plain text JSON from /audio/transcriptions."""
    if not isinstance(document, dict):
        raise AdapterError("invalid_response", diagnostic_reason="asr_openai_format")
    limit = max(chunk_offset, min(chunk_end, total_duration))
    raw_segments = document.get("segments")
    if isinstance(raw_segments, list) and raw_segments:
        segments: list[TranscriptSegment] = []
        for item in raw_segments:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip() or "\x00" in text:
                continue
            try:
                start = float(item.get("start", 0.0))
                end = float(item.get("end", start))
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(start) and math.isfinite(end)):
                continue
            abs_start = max(chunk_offset, min(limit, chunk_offset + max(0.0, start)))
            abs_end = max(abs_start, min(limit, chunk_offset + max(start, end)))
            segments.append(TranscriptSegment(abs_start, abs_end, text.strip()))
        if segments:
            return segments

    text = document.get("text")
    if isinstance(text, str):
        cleaned = text.strip()
        if not cleaned:
            return []
        if "\x00" in cleaned:
            raise AdapterError("invalid_response", diagnostic_reason="asr_openai_text")
        return [TranscriptSegment(max(0.0, chunk_offset), max(chunk_offset, limit), cleaned)]

    raise AdapterError("invalid_response", diagnostic_reason="asr_openai_format")


class OpenAICompatibleAsrAdapter:
    """Calls POST {base_url}/audio/transcriptions with optional ffmpeg chunking for long audio."""

    def __init__(
        self,
        api_key: str,
        *,
        model_version: str,
        base_url: str,
        timeout: float = DEFAULT_ASR_TIMEOUT,
        allow_private: bool | None = None,
    ):
        cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
        if not cleaned_key or any(ch.isspace() or not ch.isprintable() for ch in cleaned_key):
            raise ValueError("Invalid API key")
        if not isinstance(model_version, str) or not MODEL_ID_PATTERN.fullmatch(model_version):
            raise ValueError(f"Invalid ASR model ID: {model_version!r}")
        scheme, host, port, base_path = validate_outbound_url(base_url, allow_private=allow_private)
        self.model_version = model_version
        self._url = format_base_url(scheme, host, port, base_path) + "/audio/transcriptions"
        self._api_key = cleaned_key
        self._timeout = float(timeout)

    def upload_audio(self, path, checkpoint) -> str:
        checkpoint()
        return str(path)

    def _split_audio_chunks(self, source_path: Path, total_duration: float, tmp_dir: Path) -> list[tuple[Path, float, float]]:
        settings = get_settings()
        file_size = source_path.stat().st_size if source_path.exists() else 0
        if file_size <= MAX_SINGLE_AUDIO_BYTES and total_duration <= MAX_CHUNK_DURATION_SECONDS:
            return [(source_path, 0.0, total_duration)]

        chunk_seconds = MAX_CHUNK_DURATION_SECONDS
        if file_size > MAX_SINGLE_AUDIO_BYTES and total_duration > 0:
            ratio = MAX_SINGLE_AUDIO_BYTES / float(file_size)
            chunk_seconds = max(60.0, min(MAX_CHUNK_DURATION_SECONDS, math.floor(total_duration * ratio * 0.9)))

        chunks: list[tuple[Path, float, float]] = []
        offset = 0.0
        index = 0
        ext = source_path.suffix.lower() if source_path.suffix else ".m4a"
        if ext not in _MIME_BY_EXT:
            ext = ".m4a"
        while offset < total_duration:
            length = min(chunk_seconds, total_duration - offset)
            out_path = tmp_dir / f"chunk_{index:04d}.m4a"
            cmd = [
                settings.ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-ss",
                f"{offset:.3f}",
                "-t",
                f"{length:.3f}",
                "-i",
                str(source_path),
                "-vn",
                "-ac",
                "1",
                "-ar",
                "16000",
                "-c:a",
                "aac",
                "-b:a",
                "32k",
                str(out_path),
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=180, check=False)
            if proc.returncode != 0 or not out_path.exists() or out_path.stat().st_size == 0:
                raise AdapterError("internal", diagnostic_reason="asr_chunk_split_failed")
            chunks.append((out_path, offset, offset + length))
            offset += length
            index += 1
        return chunks

    def _post_chunk(self, chunk_path: Path, checkpoint) -> dict:
        checkpoint()
        content_type = _MIME_BY_EXT.get(chunk_path.suffix.lower(), "audio/mp4")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        data = {
            "model": self.model_version,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "segment",
        }
        with chunk_path.open("rb") as fh:
            return http_transport.request_json(
                self._url,
                "POST",
                headers=headers,
                data=data,
                files={"file": (chunk_path.name, fh, content_type)},
                checkpoint=checkpoint,
                timeout=self._timeout,
            )

    def transcribe(self, audio_url: str, audio, duration: float, checkpoint, phase) -> tuple[TranscriptSegment, ...]:
        source_path = Path(audio_url)
        effective_duration = float(duration) if duration and duration > 0 else float(getattr(audio, "end_seconds", 0.0) or 0.0)
        start_base = float(getattr(audio, "start_seconds", 0.0) or 0.0)
        phase("ASR_SUBMITTING")
        all_segments: list[TranscriptSegment] = []
        try:
            with tempfile.TemporaryDirectory(prefix="vsa-asr-chunks-") as tmp:
                chunks = self._split_audio_chunks(source_path, effective_duration, Path(tmp))
                for chunk_path, chunk_start, chunk_end in chunks:
                    checkpoint()
                    document = self._post_chunk(chunk_path, checkpoint)
                    parsed = parse_transcription_response(
                        document,
                        chunk_offset=start_base + chunk_start,
                        chunk_end=start_base + chunk_end,
                        total_duration=start_base + effective_duration,
                    )
                    all_segments.extend(parsed)
            phase("ASR_COMPLETE")
        except ProviderStatus as error:
            if error.definitive:
                phase("FINISHED")
            raise
        if all_segments:
            encoded_len = len(http_transport.encode_json_payload([[s.start_seconds, s.end_seconds, s.text] for s in all_segments]))
            if encoded_len > MAX_TRANSCRIPT_BYTES:
                raise AdapterError("evidence_budget")
        return tuple(all_segments)
