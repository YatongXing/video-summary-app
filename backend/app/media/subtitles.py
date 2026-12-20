"""Shared subtitle normalization, WebVTT parsing, and embedded subtitle extraction."""

from __future__ import annotations

import html
import json
import math
import re
import subprocess

from app.core.config import get_settings
from app.media.exec import PreprocessError, run_media_command
from app.media.formats import SAFE_FORMAT_WHITELIST

MAX_TRANSCRIPT_BYTES = 512 * 1024
MAX_CUES = 6000
TEXT_SUBTITLE_CODECS = frozenset(
    {"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text", "tx3g"}
)
_TIMING_RE = re.compile(
    r"^\s*((?:\d{1,3}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?)\s*-->\s*((?:\d{1,3}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?)(?:\s+.*)?$"
)
_TAG_RE = re.compile(r"<[^>]+>")


def language_family(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    family = value.lower().removeprefix("ai-").split("-", 1)[0]
    return family if family in ("zh", "en") else None


def encode_subtitle_document(document: object) -> bytes:
    return json.dumps(document, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def normalize_segments(rows, duration: float, *, require_coverage: bool = False) -> list[list]:
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_CUES:
        raise ValueError("Invalid cue count")
    normalized: list[list] = []
    previous, covered, right = -1.0, 0.0, 0.0
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise ValueError("Invalid cue")
        start, end, text = row
        if (
            type(start) not in (int, float)
            or type(end) not in (int, float)
            or not math.isfinite(start)
            or not math.isfinite(end)
            or not 0 <= start < end <= duration
            or start < previous
            or not isinstance(text, str)
            or not text.strip()
            or "\x00" in text
        ):
            raise ValueError("Invalid cue")
        normalized.append([float(start), float(end), text.strip()])
        previous = float(start)
        covered += max(0.0, float(end) - max(float(start), right))
        right = max(right, float(end))
    if require_coverage and (
        normalized[0][0] > duration * 0.3 or right < duration * 0.6 or covered < duration * 0.15
    ):
        raise ValueError("Insufficient subtitle coverage")
    if len(encode_subtitle_document(normalized)) > MAX_TRANSCRIPT_BYTES:
        raise ValueError("Transcript exceeds byte budget")
    return normalized


def parse_subtitle_document(raw: bytes, duration: float) -> list[list]:
    if len(raw) > MAX_TRANSCRIPT_BYTES:
        raise ValueError("Subtitle file exceeds byte budget")
    document = json.loads(raw)
    if not isinstance(document, dict) or set(document.keys()) != {"language", "segments"}:
        raise ValueError("Invalid subtitle document")
    if document["language"] not in ("zh", "en"):
        raise ValueError("Invalid subtitle language")
    return normalize_segments(document["segments"], duration, require_coverage=True)


def fit_subtitles_to_duration(raw: bytes, declared_duration: float, media_duration: float) -> bytes:
    cues = parse_subtitle_document(raw, declared_duration)
    fitted = [[start, min(end, media_duration), text] for start, end, text in cues if start < media_duration]
    lang = json.loads(raw)["language"]
    return encode_subtitle_document({
        "language": lang,
        "segments": normalize_segments(fitted, media_duration, require_coverage=True),
    })


def _parse_vtt_timestamp(value: str) -> float:
    parts = value.replace(",", ".").split(":")
    if len(parts) == 2:
        minutes, seconds = parts
        return int(minutes) * 60 + float(seconds)
    if len(parts) == 3:
        hours, minutes, seconds = parts
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    raise ValueError("Invalid WebVTT timestamp")


def _clean_cue_text(lines: list[str]) -> str:
    joined = " ".join(part.strip() for part in lines if part.strip())
    stripped = _TAG_RE.sub("", joined)
    return " ".join(html.unescape(stripped).split())


def parse_webvtt(raw: str, duration: float) -> list[list]:
    """Parse WebVTT text into normalized [start, end, text] cues within [0, duration]."""
    if not isinstance(raw, str) or not math.isfinite(duration) or duration <= 0:
        return []
    content = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    rows: list[list] = []
    previous = 0.0
    for block in re.split(r"\n{2,}", content.strip()):
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines or lines[0].strip().startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        timing_index = None
        timing_match = None
        for idx in range(min(2, len(lines))):
            match = _TIMING_RE.match(lines[idx])
            if match:
                timing_index, timing_match = idx, match
                break
        if timing_index is None or timing_match is None:
            continue
        try:
            start = _parse_vtt_timestamp(timing_match.group(1))
            end = _parse_vtt_timestamp(timing_match.group(2))
        except ValueError:
            continue
        if not math.isfinite(start) or not math.isfinite(end):
            continue
        start = round(max(previous, min(start, duration)), 3)
        end = round(max(0.0, min(end, duration)), 3)
        if start >= duration or end <= start:
            continue
        text = _clean_cue_text(lines[timing_index + 1 :])
        if not text or "\x00" in text:
            continue
        rows.append([start, end, text])
        previous = start
    if not rows:
        return []
    try:
        return normalize_segments(rows, duration, require_coverage=False)
    except ValueError:
        return []


def extract_embedded_subtitles(
    source_path, duration: float, *, checkpoint=None, timeout: float = 30.0
) -> list[list]:
    """Extract the first embedded text subtitle track; fail softly on missing or invalid tracks."""
    if not math.isfinite(duration) or duration <= 0:
        return []
    settings = get_settings()
    try:
        probe = run_media_command(
            [
                settings.ffprobe_bin,
                "-v",
                "error",
                *SAFE_FORMAT_WHITELIST,
                "-show_entries",
                "stream=index,codec_type,codec_name",
                "-of",
                "json",
                str(source_path),
            ],
            checkpoint=checkpoint,
            capture_output=True,
            check=True,
            timeout=min(15.0, timeout),
        )
        streams = json.loads(probe.stdout).get("streams", [])
        sub_streams = [s for s in streams if s.get("codec_type") == "subtitle"]
        selected = next(
            (
                idx
                for idx, stream in enumerate(sub_streams)
                if str(stream.get("codec_name") or "").lower() in TEXT_SUBTITLE_CODECS
            ),
            None,
        )
        if selected is None:
            return []
        extracted = run_media_command(
            [
                settings.ffmpeg_bin,
                "-nostdin",
                "-v",
                "error",
                *SAFE_FORMAT_WHITELIST,
                "-i",
                str(source_path),
                "-map",
                f"0:s:{selected}",
                "-f",
                "webvtt",
                "-",
            ],
            checkpoint=checkpoint,
            capture_output=True,
            check=True,
            timeout=timeout,
        )
        if len(extracted.stdout) > MAX_TRANSCRIPT_BYTES * 4:
            return []
        return parse_webvtt(extracted.stdout.decode("utf-8", errors="replace"), float(duration))
    except PreprocessError as exc:
        if exc.code == "PREPROCESS_CANCELLED":
            raise
        return []
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return []
