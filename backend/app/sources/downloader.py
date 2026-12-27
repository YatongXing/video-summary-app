"""Shared chunked Range/HTTP downloader, silent yt-dlp logger, and FFmpeg muxer."""

from __future__ import annotations

import http.client
from pathlib import Path
import re
from typing import Callable

from app.core.config import get_settings
from app.media.exec import run_media_command
from app.media.formats import SAFE_FORMAT_WHITELIST
from app.sources.base import SourceError

RANGE_BYTES = 4 * 1024 * 1024


class SilentYdlLogger:
    def debug(self, _msg):
        pass

    def warning(self, _msg):
        pass

    def error(self, _msg):
        pass


def download_track(
    ydl,
    track: dict,
    target: Path,
    max_bytes: int,
    *,
    validate_url: Callable[[str], str],
    error_factory: Callable[[str], SourceError],
    checkpoint: Callable[[], bool] | None = None,
) -> int:
    """Download a single media track using bounded Range requests (with 200 streaming fallback)."""
    from yt_dlp.networking.common import Request

    url = track.get("url") or ""
    validate_url(url)
    headers = dict(track.get("http_headers") or {})
    headers["Accept-Encoding"] = "identity"
    offset = 0
    expected: int | None = None

    with target.open("xb") as output:
        while expected is None or offset < expected:
            if checkpoint is not None and checkpoint() is False:
                raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
            end = offset + RANGE_BYTES - 1 if expected is None else min(expected - 1, offset + RANGE_BYTES - 1)
            req_headers = {**headers, "Range": f"bytes={offset}-{end}"}
            with ydl.urlopen(Request(url, headers=req_headers)) as response:
                status = getattr(response, "status", None)
                if status == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if match is None:
                        raise error_factory("NO_MEDIA")
                    start, last, length = map(int, match.groups())
                    if start != offset or last != min(end, length - 1) or expected not in (None, length):
                        raise error_factory("NO_MEDIA")
                    if length <= 0 or length > max_bytes:
                        raise error_factory("TOO_LARGE" if length > max_bytes else "NO_MEDIA")
                    expected = length
                    remaining = last - start + 1
                    while remaining:
                        if checkpoint is not None and checkpoint() is False:
                            raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
                        chunk = response.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise http.client.IncompleteRead(b"", remaining)
                        output.write(chunk)
                        remaining -= len(chunk)
                        offset += len(chunk)
                elif status == 200 and offset == 0:
                    raw_len = response.headers.get("Content-Length")
                    if raw_len is not None and str(raw_len).strip() != "":
                        try:
                            length = int(raw_len)
                        except ValueError:
                            raise error_factory("NO_MEDIA") from None
                        if length <= 0 or length > max_bytes:
                            raise error_factory("TOO_LARGE" if length > max_bytes else "NO_MEDIA")
                        expected = length
                        remaining = length
                        while remaining:
                            if checkpoint is not None and checkpoint() is False:
                                raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
                            chunk = response.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise http.client.IncompleteRead(b"", remaining)
                            output.write(chunk)
                            remaining -= len(chunk)
                            offset += len(chunk)
                    else:
                        while True:
                            if checkpoint is not None and checkpoint() is False:
                                raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            offset += len(chunk)
                            if offset > max_bytes:
                                raise error_factory("TOO_LARGE")
                            output.write(chunk)
                        if offset <= 0:
                            raise error_factory("NO_MEDIA")
                        expected = offset
                else:
                    raise error_factory("NO_MEDIA")
    return offset


def download_any(
    ydl,
    candidates: list[dict],
    target: Path,
    max_bytes: int,
    *,
    validate_url: Callable[[str], str],
    error_factory: Callable[[str], SourceError],
    too_large_code: str,
    checkpoint: Callable[[], bool] | None = None,
) -> tuple[int, dict]:
    """Try downloading candidate tracks in order until one succeeds."""
    if not candidates:
        raise error_factory("NO_MEDIA")
    last_error: Exception | None = None
    saw_too_large = False
    for track in candidates:
        target.unlink(missing_ok=True)
        try:
            written = download_track(
                ydl,
                track,
                target,
                max_bytes,
                validate_url=validate_url,
                error_factory=error_factory,
                checkpoint=checkpoint,
            )
            return written, track
        except SourceError as exc:
            if exc.code == "IMPORT_CANCELLED":
                target.unlink(missing_ok=True)
                raise
            if exc.code == too_large_code:
                saw_too_large = True
            last_error = exc
        except Exception as exc:
            last_error = exc
    target.unlink(missing_ok=True)
    if saw_too_large:
        raise error_factory("TOO_LARGE")
    if isinstance(last_error, SourceError):
        raise last_error
    raise error_factory("UNAVAILABLE") from None


def mux_video_audio(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    *,
    checkpoint: Callable[[], bool] | None = None,
) -> None:
    """Remux separate video and audio streams losslessly via FFmpeg."""
    settings = get_settings()
    run_media_command(
        [
            settings.ffmpeg_bin,
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            *SAFE_FORMAT_WHITELIST,
            "-i",
            str(video_path),
            *SAFE_FORMAT_WHITELIST,
            "-i",
            str(audio_path),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c",
            "copy",
            "-y",
            str(output_path),
        ],
        checkpoint=checkpoint,
        capture_output=True,
        check=True,
        timeout=120.0,
    )
