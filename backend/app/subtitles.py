"""Extract and parse embedded text subtitles for local video tasks without extra ASR."""

from __future__ import annotations

import html
import json
import math
import os
import re
import subprocess

from app.bilibili_evidence import MAX_TRANSCRIPT_BYTES, segments
from app.control_plane import JournalError
from app.media_exec import PreprocessError, SAFE_MOV_WHITELIST, run_media_command
from app.model_adapter import TranscriptSegment

TEXT_SUBTITLE_CODECS = frozenset(
    {"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text", "tx3g"}
)
_TIMING_RE = re.compile(
    r"^\s*((?:\d{1,3}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?)\s*-->\s*((?:\d{1,3}:)?\d{2}:\d{2}(?:[.,]\d{1,3})?)(?:\s+.*)?$"
)
_TAG_RE = re.compile(r"<[^>]+>")


def _parse_timestamp(value: str) -> float:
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
    unescaped = html.unescape(stripped)
    return " ".join(unescaped.split())


def parse_webvtt(raw: str, duration: float) -> tuple[TranscriptSegment, ...]:
    """Parse a WebVTT transcript into validated TranscriptSegments within [0, duration]."""
    if not isinstance(raw, str) or not math.isfinite(duration) or duration <= 0:
        return ()
    content = raw.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    rows: list[list[float | str]] = []
    previous = 0.0
    blocks = re.split(r"\n{2,}", content.strip())
    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip()]
        if not lines:
            continue
        head = lines[0].strip()
        if head.startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        timing_index = None
        timing_match = None
        for idx in range(min(2, len(lines))):
            match = _TIMING_RE.match(lines[idx])
            if match:
                timing_index = idx
                timing_match = match
                break
        if timing_index is None or timing_match is None:
            continue
        try:
            start = _parse_timestamp(timing_match.group(1))
            end = _parse_timestamp(timing_match.group(2))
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
        return ()
    try:
        validated = segments(rows, duration, require_coverage=False)
    except ValueError:
        return ()
    return tuple(TranscriptSegment(float(start), float(end), text) for start, end, text in validated)


def extract_embedded_subtitles(
    source_path, duration: float, *, checkpoint=None, timeout: float = 30.0
) -> tuple[TranscriptSegment, ...]:
    """Extract the first embedded text subtitle track as TranscriptSegments; fail softly on missing/invalid tracks."""
    if not math.isfinite(duration) or duration <= 0:
        return ()
    try:
        probe = run_media_command(
            [
                os.getenv("FFPROBE_BIN", "ffprobe"),
                "-v",
                "error",
                *SAFE_MOV_WHITELIST,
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
        subtitle_streams = [s for s in streams if s.get("codec_type") == "subtitle"]
        selected = next(
            (
                idx
                for idx, stream in enumerate(subtitle_streams)
                if str(stream.get("codec_name") or "").lower() in TEXT_SUBTITLE_CODECS
            ),
            None,
        )
        if selected is None:
            return ()
        extracted = run_media_command(
            [
                os.getenv("FFMPEG_BIN", "ffmpeg"),
                "-nostdin",
                "-v",
                "error",
                *SAFE_MOV_WHITELIST,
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
            return ()
        return parse_webvtt(extracted.stdout.decode("utf-8", errors="replace"), float(duration))
    except JournalError:
        raise
    except PreprocessError as error:
        if error.code == "PREPROCESS_CANCELLED":
            raise
        return ()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return ()
