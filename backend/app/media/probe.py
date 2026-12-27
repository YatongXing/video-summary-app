"""Fast single-pass ffprobe media validation against the safe multi-format allowlist."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess

from app.core.config import get_settings
from app.core.errors import InputError
from app.media.exec import PreprocessError, run_media_command
from app.media.formats import (
    ALLOWED_AUDIO_CODECS,
    ALLOWED_VIDEO_CODECS,
    SAFE_FORMAT_WHITELIST,
    container_from_format_names,
)


def _finite(value, default: float = 0.0) -> float:
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    except (ValueError, TypeError):
        return default


@dataclass(frozen=True)
class MediaInfo:
    duration_seconds: float
    has_audio: bool
    container: str
    video_codec: str | None = None
    audio_codec: str | None = None
    origin_seconds: float = 0.0
    video_stream_count: int = 0
    audio_stream_count: int = 0
    primary_audio_start_time: float | None = None


def probe_media(
    path: Path,
    *,
    filename: str | None = None,
    runner=None,
    max_bytes: int | None = None,
    max_duration: float | None = None,
) -> MediaInfo:
    """Validate container, codecs, size, duration, and stream timing using a single ffprobe call."""
    settings = get_settings()
    byte_limit = settings.media_max_bytes if max_bytes is None else max_bytes
    duration_limit = settings.media_max_duration_seconds if max_duration is None else max_duration
    exec_fn = run_media_command if runner is None else runner

    size = path.stat().st_size
    if size > byte_limit:
        raise InputError("FILE_TOO_LARGE", "单个视频不能超过 2 GB。", 413)
    if size <= 0:
        raise InputError("INVALID_MEDIA", "视频文件为空。")

    try:
        probe = exec_fn(
            [
                settings.ffprobe_bin,
                "-v",
                "error",
                *SAFE_FORMAT_WHITELIST,
                "-show_entries",
                "format=format_name,duration,start_time:stream=index,codec_type,codec_name,duration,start_time",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            timeout=settings.media_probe_timeout_seconds,
            check=True,
        )
        data = json.loads(probe.stdout)
        fmt = data.get("format") or {}
        container = container_from_format_names(fmt.get("format_name", ""), filename or path.name)
        if container is None:
            raise InputError(
                "UNSUPPORTED_MEDIA",
                "不支持的视频容器格式。支持 MP4/MOV/MKV/WebM/AVI/FLV/TS。",
            )

        streams = data.get("streams") or []
        videos = [s for s in streams if s.get("codec_type") == "video"]
        audios = [s for s in streams if s.get("codec_type") == "audio"]
        if not videos:
            raise InputError("UNSUPPORTED_MEDIA", "文件中未找到有效的视频轨道。")

        video_codec = (videos[0].get("codec_name") or "").lower()
        if any((s.get("codec_name") or "").lower() not in ALLOWED_VIDEO_CODECS for s in videos):
            raise InputError("UNSUPPORTED_MEDIA", "不支持的视频编码格式。")
        audio_codec = (audios[0].get("codec_name") or "").lower() if audios else None
        if any((s.get("codec_name") or "").lower() not in ALLOWED_AUDIO_CODECS for s in audios):
            raise InputError("UNSUPPORTED_MEDIA", "不支持的音频编码格式。")

        raw_duration = fmt.get("duration") or videos[0].get("duration")
        duration = float(raw_duration)
        if not math.isfinite(duration) or duration <= 0:
            raise InputError("INVALID_MEDIA", "无法读取有效的视频时长。")
        if duration > duration_limit:
            raise InputError("VIDEO_TOO_LONG", "视频时长不能超过 2 小时。")

        origin = _finite(fmt.get("start_time"), 0.0)
        primary_audio_start = (
            _finite(audios[0].get("start_time"), origin) if audios else None
        )

        return MediaInfo(
            duration_seconds=duration,
            has_audio=bool(audios),
            container=container,
            video_codec=video_codec,
            audio_codec=audio_codec,
            origin_seconds=origin,
            video_stream_count=len(videos),
            audio_stream_count=len(audios),
            primary_audio_start_time=primary_audio_start,
        )
    except InputError:
        raise
    except PreprocessError as exc:
        if exc.code == "PREPROCESS_TIMEOUT":
            raise InputError("MEDIA_TIMEOUT", "媒体探测超时，请稍后重试。", 422) from None
        raise InputError("INVALID_MEDIA", "视频无效、损坏或不符合支持的格式。") from None
    except FileNotFoundError:
        raise InputError("MEDIA_SERVICE_UNAVAILABLE", "媒体校验服务暂不可用。", 503) from None
    except subprocess.TimeoutExpired:
        raise InputError("MEDIA_TIMEOUT", "媒体探测超时，请稍后重试。", 422) from None
    except (subprocess.CalledProcessError, ValueError, KeyError, TypeError, OSError):
        raise InputError("INVALID_MEDIA", "视频无效、损坏或不符合支持的格式。") from None


def probe_audio_only(path: Path, *, expected_duration: float | None = None, runner=None) -> MediaInfo:
    """Validate an audio-only asset (e.g. downloaded M4A/Opus track) via ffprobe."""
    settings = get_settings()
    exec_fn = run_media_command if runner is None else runner
    try:
        probe = exec_fn(
            [
                settings.ffprobe_bin,
                "-v",
                "error",
                *SAFE_FORMAT_WHITELIST,
                "-show_entries",
                "format=format_name,duration,start_time:stream=codec_type,codec_name,duration,start_time",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            timeout=settings.media_probe_timeout_seconds,
            check=True,
        )
        data = json.loads(probe.stdout)
        fmt = data.get("format") or {}
        streams = [s for s in (data.get("streams") or []) if s.get("codec_type") == "audio"]
        if not streams:
            raise ValueError("No audio stream")
        codec = (streams[0].get("codec_name") or "").lower()
        if codec not in ALLOWED_AUDIO_CODECS:
            raise ValueError("Unsupported audio codec")
        raw_duration = streams[0].get("duration") or fmt.get("duration")
        duration = float(raw_duration)
        if not math.isfinite(duration) or not 0 < duration <= settings.media_max_duration_seconds:
            raise ValueError("Invalid audio duration")
        if expected_duration is not None and abs(duration - expected_duration) > 3.0:
            raise ValueError("Audio duration mismatch")
        origin = _finite(fmt.get("start_time"), 0.0)
        container = "m4a" if codec == "aac" else ("webm" if codec in ("opus", "vorbis") else "mp3")
        return MediaInfo(
            duration_seconds=duration,
            has_audio=True,
            container=container,
            audio_codec=codec,
            origin_seconds=origin,
            audio_stream_count=len(streams),
            primary_audio_start_time=_finite(streams[0].get("start_time"), origin),
        )
    except InputError:
        raise
    except (subprocess.CalledProcessError, PreprocessError, ValueError, KeyError, TypeError, OSError):
        raise InputError("INVALID_MEDIA", "音轨不完整或无法识别。") from None
