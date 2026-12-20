"""Unified single-pass media preparation pipeline (keyframes, contact sheets, audio)."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
import logging
import math
from pathlib import Path
import re
import subprocess
import tempfile
import wave

from app.core.config import get_settings
from app.media.exec import (
    ASTATS_FILTER,
    PreprocessError,
    check_media_checkpoint,
    is_digital_silence,
    run_media_command,
)
from app.media.formats import SAFE_FORMAT_WHITELIST
from app.media.probe import probe_media

logger = logging.getLogger(__name__)

POLICY_KEYFRAMES = "unified-keyframes-v1"
POLICY_CONTACT_SHEETS = "unified-contact-sheets-v1"

SHEET_SIZE = 4
SHEET_CELL_WIDTH = 960
SHEET_CELL_HEIGHT = 540
SHEET_INTERVAL = 6.0
SHEET_MAX_SAMPLES = 1000
MAX_FRAME_BYTES = 192 * 1024
DEFAULT_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


@dataclass(frozen=True)
class PreparedFrame:
    path: Path = field(repr=False)
    timestamp_seconds: float
    track_index: int = 0
    sampled_seconds: tuple[float, ...] = ()


@dataclass(frozen=True)
class PreparedAudio:
    path: Path = field(repr=False)
    start_seconds: float
    end_seconds: float
    track_index: int = 0


@dataclass(frozen=True)
class PreparedMedia:
    duration_seconds: float
    frames: tuple[PreparedFrame, ...]
    audio: PreparedAudio | None
    audio_tracks: tuple[PreparedAudio, ...]
    limitations: tuple[str, ...]
    policy_version: str
    directory: Path = field(repr=False)


def _finite(value, default: float = 0.0) -> float:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    except (ValueError, TypeError):
        return default


def _probe_streams(source: Path, checkpoint, timeout: float) -> tuple[float, list[dict], list[dict]]:
    settings = get_settings()
    probe = run_media_command(
        [
            settings.ffprobe_bin,
            "-v",
            "error",
            *SAFE_FORMAT_WHITELIST,
            "-show_entries",
            "format=start_time:stream=index,codec_type,start_time,duration",
            "-of",
            "json",
            str(source),
        ],
        checkpoint=checkpoint,
        capture_output=True,
        check=True,
        timeout=min(120.0, timeout),
    )
    metadata = json.loads(probe.stdout)
    origin = _finite((metadata.get("format") or {}).get("start_time"))
    streams = metadata.get("streams") or []
    videos = [s for s in streams if s.get("codec_type") == "video"]
    audios = [s for s in streams if s.get("codec_type") == "audio"]
    return origin, videos, audios


def _parse_showinfo_timestamps(stderr: bytes, origin: float, duration: float) -> dict[int, list[float]]:
    timestamps: dict[int, list[float]] = {}
    for line in stderr.decode("utf-8", errors="replace").splitlines():
        match = re.search(r"showinfo@v(\d+).*?pts_time:([-+\d.eE]+)", line)
        if not match:
            continue
        index = int(match.group(1))
        stamp = float(match.group(2)) - origin
        if not math.isfinite(stamp) or stamp < -0.05 or stamp > duration + 0.05:
            continue
        clamped = min(duration, max(0.0, stamp))
        bucket = timestamps.setdefault(index, [])
        if not bucket or clamped > bucket[-1]:
            bucket.append(clamped)
        else:
            bucket.append(bucket[-1] + 0.001)
    return timestamps


def _base_ffmpeg(verbose: str = "info", *, safe_video_input: bool = True) -> list[str]:
    settings = get_settings()
    cmd = [
        settings.ffmpeg_bin,
        "-nostdin",
        "-v",
        verbose,
        "-xerror",
    ]
    if safe_video_input:
        cmd.extend(SAFE_FORMAT_WHITELIST)
    else:
        cmd.extend(["-protocol_whitelist", "file,pipe"])
    cmd.extend(["-threads", "2"])
    return cmd


def extract_keyframes(
    source: Path,
    work_dir: Path,
    duration: float,
    origin: float,
    *,
    max_frames: int | None = 12,
    width: int | None = None,
    interval: float | None = None,
    checkpoint=None,
    timeout: float = 600.0,
) -> tuple[tuple[PreparedFrame, ...], list[str]]:
    """Single-pass FFmpeg keyframe extraction with accurate PTS timestamps."""
    settings = get_settings()
    target_width = width or settings.preprocess_frame_width
    step = interval or settings.preprocess_frame_interval_seconds
    limitations: list[str] = []
    if max_frames is not None and max_frames > 1:
        step = max(step, duration / (max_frames - 1))
        target_width = min(target_width, 768)

    scale = (
        f"scale='min({target_width},iw)':'min({target_width},ih)':"
        "force_original_aspect_ratio=decrease:force_divisible_by=2"
    )
    vf = f"[0:v:0]select='isnan(prev_selected_t)+gte(t-prev_selected_t,{step})',{scale},showinfo@v0[v0]"
    limit_args = [] if max_frames is None else ["-frames:v", str(max_frames)]
    cmd = [
        *_base_ffmpeg("info"),
        "-copyts",
        "-i",
        str(source),
        "-filter_complex_threads",
        "1",
        "-filter_complex",
        vf,
        "-map",
        "[v0]",
        "-fps_mode",
        "vfr",
        "-q:v",
        "3",
        *limit_args,
        str(work_dir / "frame-0-%06d.jpg"),
    ]
    extracted = run_media_command(cmd, checkpoint=checkpoint, capture_output=True, check=True, timeout=timeout)
    paths = sorted(work_dir.glob("frame-0-*.jpg"))
    stamps = _parse_showinfo_timestamps(extracted.stderr, origin, duration).get(0, [])
    if not paths:
        raise PreprocessError("PREPROCESS_NO_FRAMES", "USER_INPUT")
    if len(stamps) != len(paths):
        stamps = [round(i * duration / max(1, len(paths) - 1), 3) for i in range(len(paths))]

    frames = tuple(PreparedFrame(path=p, timestamp_seconds=min(duration, max(0.0, s)), track_index=0) for p, s in zip(paths, stamps))
    limitations.append(
        f"Visual evidence is sampled at approximately {step:g} second intervals; events between frames may be missing."
    )
    return frames, limitations


def _format_label(timestamp: float) -> str:
    minutes, seconds = divmod(int(timestamp), 60)
    label = f"{minutes:02d}\\:{seconds:02d}"
    frac = timestamp % 1
    if frac >= 0.01:
        label += f"{frac:.2f}"[1:].rstrip("0")
    return label


def _build_contact_sheet(
    cells: list[tuple[float, Path]],
    output_path: Path,
    *,
    checkpoint,
    timeout: float,
) -> Path:
    """Assemble up to 4 cells into a single bounded 2x2 JPEG contact sheet."""
    has_font = Path(DEFAULT_FONT_PATH).is_file()
    filters: list[str] = []
    for index, (timestamp, _) in enumerate(cells):
        chain = f"[{index}:v]setsar=1,scale={SHEET_CELL_WIDTH}:{SHEET_CELL_HEIGHT}:flags=lanczos"
        if has_font:
            label = _format_label(timestamp)
            chain += (
                f",drawtext=fontfile={DEFAULT_FONT_PATH}:text='{label}':"
                "fontsize=48:fontcolor=yellow:borderw=1:bordercolor=black:x=10:y=10"
            )
        filters.append(f"{chain}[cell{index}]")
    for index in range(len(cells), SHEET_SIZE):
        filters.append(f"color=c=black:s={SHEET_CELL_WIDTH}x{SHEET_CELL_HEIGHT}:d=1[cell{index}]")
    refs = "".join(f"[cell{i}]" for i in range(SHEET_SIZE))
    filters.append(
        f"{refs}xstack=inputs=4:layout=0_0|{SHEET_CELL_WIDTH}_0|0_{SHEET_CELL_HEIGHT}|{SHEET_CELL_WIDTH}_{SHEET_CELL_HEIGHT}[sheet]"
    )

    cmd = _base_ffmpeg("error", safe_video_input=False)
    for _, cell_path in cells:
        cmd.extend(["-i", str(cell_path)])
    cmd.extend([
        "-filter_complex_threads", "1",
        "-filter_complex", ";".join(filters),
        "-map", "[sheet]",
        "-frames:v", "1",
        "-threads", "1",
    ])
    for quality in (3, 6, 10, 16, 24, 31):
        run_media_command(
            [*cmd, "-q:v", str(quality), "-y", str(output_path)],
            checkpoint=checkpoint,
            capture_output=True,
            check=True,
            timeout=timeout,
        )
        if 0 < output_path.stat().st_size <= MAX_FRAME_BYTES:
            return output_path
    raise PreprocessError("PREPROCESS_EVIDENCE_BUDGET")


def extract_contact_sheets(
    source: Path,
    work_dir: Path,
    duration: float,
    origin: float,
    *,
    max_samples: int = SHEET_MAX_SAMPLES,
    interval: float = SHEET_INTERVAL,
    checkpoint=None,
    timeout: float = 600.0,
) -> tuple[tuple[PreparedFrame, ...], list[str]]:
    """Single-pass FFmpeg extraction + dedup + 2x2 contact sheet assembly."""
    effective_interval = max(interval, duration / max(1, max_samples - 1))
    vf = (
        f"[0:v:0]select='isnan(prev_selected_t)+gte(t-prev_selected_t,{effective_interval})',"
        f"scale={SHEET_CELL_WIDTH}:{SHEET_CELL_HEIGHT}:flags=lanczos,showinfo@v0[v0]"
    )
    cells_dir = work_dir / "cells"
    cells_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        *_base_ffmpeg("info"),
        "-copyts",
        "-i",
        str(source),
        "-filter_complex_threads",
        "1",
        "-filter_complex",
        vf,
        "-map",
        "[v0]",
        "-fps_mode",
        "vfr",
        "-q:v",
        "3",
        "-frames:v",
        str(max_samples),
        str(cells_dir / "cell-%06d.jpg"),
    ]
    extracted = run_media_command(cmd, checkpoint=checkpoint, capture_output=True, check=True, timeout=timeout)
    raw_paths = sorted(cells_dir.glob("cell-*.jpg"))
    if not raw_paths:
        raise PreprocessError("PREPROCESS_NO_FRAMES", "USER_INPUT")
    raw_stamps = _parse_showinfo_timestamps(extracted.stderr, origin, duration).get(0, [])
    if len(raw_stamps) != len(raw_paths):
        raw_stamps = [round(i * duration / max(1, len(raw_paths) - 1), 3) for i in range(len(raw_paths))]

    # Deduplicate consecutive identical frames while always keeping the final frame.
    unique_cells: list[tuple[float, Path]] = []
    prev_digest: bytes | None = None
    last_idx = len(raw_paths) - 1
    for idx, (path, stamp) in enumerate(zip(raw_paths, raw_stamps)):
        digest = sha256(path.read_bytes()).digest()
        if digest == prev_digest and idx != last_idx:
            path.unlink(missing_ok=True)
            continue
        prev_digest = digest
        unique_cells.append((min(duration, max(0.0, stamp)), path))

    sheets: list[PreparedFrame] = []
    for sheet_idx in range(0, len(unique_cells), SHEET_SIZE):
        group = unique_cells[sheet_idx : sheet_idx + SHEET_SIZE]
        stamps = tuple(round(stamp, 3) for stamp, _ in group)
        sheet_path = work_dir / f"sheet-{sheet_idx // SHEET_SIZE:04d}.jpg"
        _build_contact_sheet(group, sheet_path, checkpoint=checkpoint, timeout=min(60.0, timeout))
        sheets.append(
            PreparedFrame(
                path=sheet_path,
                timestamp_seconds=stamps[0],
                track_index=0,
                sampled_seconds=stamps,
            )
        )
        for _, cell_path in group:
            cell_path.unlink(missing_ok=True)

    try:
        cells_dir.rmdir()
    except OSError:
        pass

    limitations = [
        f"Up to {max_samples} time points span the video, about {effective_interval:g} seconds apart. "
        "Repeated frames may be omitted. Blank cells are padding. Events between samples may be missing."
    ]
    return tuple(sheets), limitations


def extract_audio_track(
    source: Path,
    work_dir: Path,
    duration: float,
    origin: float,
    audio_stream: dict,
    *,
    compressed: bool = True,
    checkpoint=None,
    timeout: float = 600.0,
) -> tuple[PreparedAudio | None, bool]:
    """Extract and normalize the primary audio track to 16kHz mono AAC (or PCM WAV)."""
    settings = get_settings()
    offset = _finite(audio_stream.get("start_time"), origin) - origin
    start = max(0.0, offset)
    if start >= duration:
        return None, False

    extension = "m4a" if compressed else "wav"
    out_path = work_dir / f"audio-0.{extension}"
    filters = (
        f"asetpts=PTS-STARTPTS,atrim=start={max(0.0, -offset)}:"
        f"duration={max(0.0, duration - start)},asetpts=PTS-STARTPTS"
    )
    if compressed:
        filters += (
            "," + ASTATS_FILTER
            + ",aresample=16000:ochl=mono,asetnsamples=n=1024:p=0,"
            "asetpts='if(isnan(PREV_OUTPTS),PTS,max(PTS,PREV_OUTPTS+1))'"
        )
        codec_args = ["-c:a", "aac", "-profile:a", "aac_low", "-b:a", "48k", "-movflags", "+faststart"]
    else:
        codec_args = ["-c:a", "pcm_s16le"]

    cmd = [
        *_base_ffmpeg("info"),
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-vn",
        "-af",
        filters,
        "-ac",
        "1",
        "-ar",
        "16000",
        *codec_args,
        str(out_path),
    ]
    encoded = run_media_command(cmd, checkpoint=checkpoint, capture_output=True, check=True, timeout=timeout)
    if compressed and is_digital_silence(encoded.stderr):
        out_path.unlink(missing_ok=True)
        return None, True

    if compressed:
        probe = run_media_command(
            [
                settings.ffprobe_bin,
                "-v",
                "error",
                "-show_entries",
                "stream=duration",
                "-of",
                "json",
                str(out_path),
            ],
            checkpoint=checkpoint,
            capture_output=True,
            check=True,
            timeout=min(60.0, timeout),
        )
        streams = json.loads(probe.stdout).get("streams") or []
        track_duration = _finite(streams[0].get("duration") if streams else 0.0)
    else:
        with wave.open(str(out_path), "rb") as wav_file:
            track_duration = wav_file.getnframes() / wav_file.getframerate()

    if track_duration <= 0:
        out_path.unlink(missing_ok=True)
        return None, False
    return PreparedAudio(path=out_path, start_seconds=start, end_seconds=min(duration, start + track_duration), track_index=0), False


def prepare_audio_only(
    source_path: Path,
    work_dir: Path,
    *,
    compressed: bool = True,
    checkpoint=None,
) -> tuple[PreparedAudio | None, bool, float]:
    """Extract only the primary audio track from a video/audio file."""
    settings = get_settings()
    source = Path(source_path).resolve()
    owned = Path(tempfile.mkdtemp(prefix="audio-", dir=Path(work_dir).resolve()))
    origin, _, audios = _probe_streams(source, checkpoint, settings.preprocess_timeout_seconds)
    info = probe_media(source) if not audios else None
    duration = info.duration_seconds if info else _probe_duration(source, checkpoint)
    if not audios:
        return None, False, duration
    audio, silent = extract_audio_track(
        source,
        owned,
        duration,
        origin,
        audios[0],
        compressed=compressed,
        checkpoint=checkpoint,
        timeout=settings.preprocess_timeout_seconds,
    )
    return audio, silent, duration


def _probe_duration(source: Path, checkpoint) -> float:
    settings = get_settings()
    probe = run_media_command(
        [
            settings.ffprobe_bin,
            "-v",
            "error",
            *SAFE_FORMAT_WHITELIST,
            "-show_entries",
            "format=duration:stream=duration",
            "-of",
            "json",
            str(source),
        ],
        checkpoint=checkpoint,
        capture_output=True,
        check=True,
        timeout=settings.media_probe_timeout_seconds,
    )
    data = json.loads(probe.stdout)
    raw = (data.get("format") or {}).get("duration")
    if raw is None:
        streams = data.get("streams") or []
        raw = streams[0].get("duration") if streams else None
    duration = float(raw)
    if not math.isfinite(duration) or duration <= 0:
        raise PreprocessError("PREPROCESS_TIMELINE")
    return duration


def prepare_media(
    source_path: Path,
    work_dir: Path,
    *,
    mode: str = "keyframes",
    max_frames: int | None = 12,
    extract_audio: bool = True,
    compressed_audio: bool = True,
    checkpoint=None,
) -> PreparedMedia:
    """Unified media preparation supporting both keyframes and 2x2 contact sheets."""
    settings = get_settings()
    source = Path(source_path).resolve()
    parent = Path(work_dir).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    owned = Path(tempfile.mkdtemp(prefix="evidence-", dir=parent))
    try:
        check_media_checkpoint(checkpoint)
        runner = lambda command, **kwargs: run_media_command(command, checkpoint=checkpoint, **kwargs)
        info = probe_media(source, runner=runner)
        origin, videos, audios = _probe_streams(source, checkpoint, settings.preprocess_timeout_seconds)
        if not videos:
            raise PreprocessError("PREPROCESS_NO_FRAMES", "USER_INPUT")

        if mode == "contact_sheets":
            frames, limitations = extract_contact_sheets(
                source,
                owned,
                info.duration_seconds,
                origin,
                checkpoint=checkpoint,
                timeout=settings.preprocess_timeout_seconds,
            )
            policy_version = POLICY_CONTACT_SHEETS
        else:
            frames, limitations = extract_keyframes(
                source,
                owned,
                info.duration_seconds,
                origin,
                max_frames=max_frames,
                checkpoint=checkpoint,
                timeout=settings.preprocess_timeout_seconds,
            )
            policy_version = POLICY_KEYFRAMES

        if len(videos) > 1 or len(audios) > 1:
            limitations.append("Only the first video and audio tracks are analyzed.")

        audio_tracks: list[PreparedAudio] = []
        silent_audio = False
        if extract_audio and audios:
            audio, silent_audio = extract_audio_track(
                source,
                owned,
                info.duration_seconds,
                origin,
                audios[0],
                compressed=compressed_audio,
                checkpoint=checkpoint,
                timeout=settings.preprocess_timeout_seconds,
            )
            if audio is not None:
                audio_tracks.append(audio)

        if silent_audio:
            limitations.append("The first audio track is near the digital silence floor.")
        elif extract_audio and not audio_tracks:
            limitations.append("No usable audio track was found.")

        return PreparedMedia(
            duration_seconds=info.duration_seconds,
            frames=frames,
            audio=audio_tracks[0] if audio_tracks else None,
            audio_tracks=tuple(audio_tracks),
            limitations=tuple(limitations),
            policy_version=policy_version,
            directory=owned,
        )
    except PreprocessError:
        raise
    except Exception as exc:
        logger.warning("Unified media preparation failed: %s", type(exc).__name__)
        raise PreprocessError("PREPROCESS_FAILED") from exc
