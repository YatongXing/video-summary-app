"""YouTube source provider using yt-dlp (Deno + optional PO Token sidecar) with SSRF/proxy-safe extraction."""

from __future__ import annotations

import http.client
import json
import logging
import math
from pathlib import Path
import re
import shutil
import subprocess
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from app.core.config import get_settings
from app.media.exec import run_media_command
from app.media.formats import SAFE_FORMAT_WHITELIST
from app.media.subtitles import (
    MAX_CUES,
    MAX_TRANSCRIPT_BYTES,
    encode_subtitle_document,
    normalize_segments,
    parse_webvtt,
)
from app.sources.base import (
    AUDIO_ONLY,
    FULL_MEDIA,
    PLATFORM_SUBTITLES,
    FetchedSource,
    ParsedSource,
    SourceError,
    validate_public_https_url,
)

logger = logging.getLogger(__name__)

YOUTUBE_HOSTS = frozenset({
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
})
CDN_SUFFIXES = ("googlevideo.com",)
SUBTITLE_HOSTS = frozenset({
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "video.google.com",
})
SUBTITLE_SUFFIXES = ("youtube.com", "googlevideo.com", "ytimg.com")
ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks4", "socks4a", "socks5", "socks5h"})
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_UNSAFE_FILENAME_RE = re.compile(r'[/\\:*?"<>|]+')

MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_VISUAL_BYTES = 256 * 1024 * 1024
MAX_SUBTITLE_RAW_BYTES = 4 * 1024 * 1024
MAX_DISPLAY_FILENAME_CHARS = 160
MAX_VISUAL_HEIGHT = 720
RANGE_BYTES = 4 * 1024 * 1024
MAX_SUBTITLE_CANDIDATES = 4

_ERRORS = {
    "URL_INVALID": (422, "请输入有效的 HTTPS YouTube 单视频链接。"),
    "PLAYLIST_UNSUPPORTED": (422, "暂不支持纯播放列表链接，请提交具体视频链接。"),
    "LIVE_UNSUPPORTED": (422, "暂不支持正在直播或未开播的视频，请等待回放结束后再试。"),
    "RESTRICTED": (422, "此 YouTube 视频受限或触发验证，请稍后重试或检查 Cookie / PO Token 配置。"),
    "TOO_LONG": (422, "YouTube 视频时长超过允许上限。"),
    "TOO_LARGE": (413, "YouTube 视频超过导入大小上限。"),
    "TIMEOUT": (504, "YouTube 下载超时。"),
    "NO_AUDIO": (422, "未找到可用音轨，请尝试勾选“结合画面”。"),
    "NO_MEDIA": (422, "没有可校验的完整音视频。"),
    "UNAVAILABLE": (503, "YouTube 下载暂不可用。"),
}


def _failure(code: str) -> SourceError:
    status, message = _ERRORS.get(code, _ERRORS["UNAVAILABLE"])
    return SourceError("YOUTUBE_" + code, message, status)


def parse_youtube_url(value: str) -> str:
    """Validate and extract the 11-character YouTube video ID from a supported HTTPS URL."""
    if not isinstance(value, str) or not value or any(not ch.isprintable() or ch.isspace() for ch in value):
        raise _failure("URL_INVALID")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        raise _failure("URL_INVALID") from None

    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        parsed.scheme != "https"
        or host not in YOUTUBE_HOSTS
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise _failure("URL_INVALID")

    path = parsed.path or "/"
    if host == "youtu.be":
        match = re.fullmatch(r"/([A-Za-z0-9_-]{11})/?", path)
        if not match:
            raise _failure("URL_INVALID")
        return match.group(1)

    if path in ("/playlist", "/playlist/"):
        raise _failure("PLAYLIST_UNSUPPORTED")

    if path in ("/watch", "/watch/"):
        try:
            params = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=64)
        except ValueError:
            raise _failure("URL_INVALID") from None
        v_values = params.get("v")
        if not v_values or len(v_values) != 1 or not VIDEO_ID_RE.fullmatch(v_values[0]):
            raise _failure("URL_INVALID")
        return v_values[0]

    match = re.fullmatch(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})/?", path)
    if match:
        return match.group(1)

    raise _failure("URL_INVALID")


def build_display_filename(title: str | None, video_id: str, ext: str) -> str:
    """Build a sanitized display filename from video title, ID, and extension (never used as disk path)."""
    clean_ext = ext.lstrip(".").lower() or "mp4"
    raw = str(title or "")
    cleaned = "".join(ch if ch.isprintable() else " " for ch in raw)
    cleaned = _UNSAFE_FILENAME_RE.sub(" ", cleaned)
    cleaned = " ".join(cleaned.split()).strip(" .")
    if not cleaned:
        return f"youtube-{video_id}.{clean_ext}"

    suffix = f" [{video_id}].{clean_ext}"
    max_title_len = MAX_DISPLAY_FILENAME_CHARS - len(suffix)
    if max_title_len <= 0:
        return f"youtube-{video_id}.{clean_ext}"
    if len(cleaned) > max_title_len:
        cleaned = cleaned[:max_title_len].rstrip(" .")
    if not cleaned:
        return f"youtube-{video_id}.{clean_ext}"
    return f"{cleaned}{suffix}"


def _normalized_proxy(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or any(ch.isspace() or not ch.isprintable() for ch in cleaned):
        return None
    try:
        parsed = urlsplit(cleaned)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ALLOWED_PROXY_SCHEMES or not parsed.hostname:
        return None
    return cleaned


def _validate_cdn_url(url: str, *, use_proxy: bool = False, resolve_dns: bool = True) -> str:
    return validate_public_https_url(
        url,
        allowed_hosts=frozenset(),
        allowed_suffixes=CDN_SUFFIXES,
        resolve_dns=(resolve_dns and not use_proxy),
        allow_high_ports=True,
    )


def _permitted_cdn_url(url: str, *, use_proxy: bool = False) -> bool:
    try:
        _validate_cdn_url(url, use_proxy=use_proxy, resolve_dns=False)
        return True
    except SourceError:
        return False


def _validate_subtitle_url(url: str, *, use_proxy: bool = False) -> str:
    return validate_public_https_url(
        url,
        allowed_hosts=SUBTITLE_HOSTS,
        allowed_suffixes=SUBTITLE_SUFFIXES,
        resolve_dns=(not use_proxy),
        allow_high_ports=False,
    )


def _prepare_cookies_copy(cookies_path: str | None, work_dir: Path) -> str | None:
    """Copy a configured cookies.txt into the task's private temp dir so :ro mounts and concurrency are safe."""
    if not cookies_path:
        return None
    src = Path(cookies_path.strip())
    if not cookies_path.strip():
        return None
    try:
        if not src.is_file():
            logger.warning("Configured YOUTUBE_COOKIES_FILE is missing or not a file")
            return None
        dst = work_dir / "cookies.txt"
        shutil.copyfile(src, dst)
        return str(dst)
    except OSError as exc:
        logger.warning("Failed to copy YOUTUBE_COOKIES_FILE: %s", type(exc).__name__)
        return None


def _is_translated_subtitle_url(url: str) -> bool:
    try:
        params = parse_qs(urlsplit(url).query, keep_blank_values=True)
    except ValueError:
        return False
    return bool(params.get("tlang"))


def _base_lang(value: str | None) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip().lower().split("-", 1)[0].split("_", 1)[0]


def _pick_track_url(tracks: object) -> list[tuple[str, str]]:
    """Extract (url, ext) pairs from a yt-dlp subtitle track list, preferring json3 then vtt."""
    if not isinstance(tracks, list):
        return []
    ranked: list[tuple[int, str, str]] = []
    for item in tracks:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url or _is_translated_subtitle_url(url):
            continue
        ext = str(item.get("ext") or "").strip().lower()
        if ext == "json3":
            rank = 0
        elif ext == "vtt":
            rank = 1
        else:
            continue
        ranked.append((rank, url, ext))
    ranked.sort(key=lambda entry: entry[0])
    return [(url, ext) for _, url, ext in ranked]


def select_subtitle_candidates(info: dict, *, limit: int = MAX_SUBTITLE_CANDIDATES) -> list[tuple[str, str]]:
    """Select candidate subtitle URLs: manual > original auto captions, any language, json3 > vtt."""
    raw_lang = str(info.get("language") or "").strip().lower()
    base = _base_lang(raw_lang)

    def sort_lang_keys(keys: list[str], *, orig_first: bool = False) -> list[str]:
        def key_fn(lang: str) -> tuple[int, str]:
            norm = lang.strip().lower()
            is_orig = norm.endswith("-orig")
            lang_no_orig = norm[:-5] if is_orig else norm
            lang_base = _base_lang(lang_no_orig)
            if orig_first:
                if is_orig:
                    return (0, norm)
                if raw_lang and lang_no_orig == raw_lang:
                    return (1, norm)
                if base and lang_base == base:
                    return (2, norm)
                return (3, norm)
            if raw_lang and lang_no_orig == raw_lang:
                return (0, norm)
            if base and lang_base == base:
                return (1, norm)
            if is_orig:
                return (2, norm)
            return (3, norm)

        return sorted(keys, key=key_fn)

    candidates: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    def append_from(mapping: object, *, orig_only_or_declared: bool) -> None:
        if not isinstance(mapping, dict):
            return
        usable_keys = [k for k in mapping.keys() if isinstance(k, str) and k.strip().lower() != "live_chat"]
        for key in sort_lang_keys(usable_keys, orig_first=orig_only_or_declared):
            if orig_only_or_declared:
                norm = key.strip().lower()
                is_orig = norm.endswith("-orig")
                lang_no_orig = norm[:-5] if is_orig else norm
                matches_declared = bool(
                    raw_lang and (lang_no_orig == raw_lang or (base and _base_lang(lang_no_orig) == base))
                )
                if not is_orig and not matches_declared:
                    continue
            for url, ext in _pick_track_url(mapping.get(key)):
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                candidates.append((url, ext))
                if len(candidates) >= limit:
                    return

    append_from(info.get("subtitles"), orig_only_or_declared=False)
    if len(candidates) < limit:
        append_from(info.get("automatic_captions"), orig_only_or_declared=True)
    return candidates


def _merge_short_cues(
    rows: list[list],
    *,
    max_gap: float = 0.5,
    max_span: float = 12.0,
    max_chars: int = 220,
) -> list[list]:
    if not rows:
        return []
    merged: list[list] = [[float(rows[0][0]), float(rows[0][1]), str(rows[0][2])]]
    for start, end, text in rows[1:]:
        prev = merged[-1]
        gap = float(start) - prev[1]
        combined_span = max(prev[1], float(end)) - prev[0]
        combined_text = f"{prev[2]} {text}".strip()
        if gap <= max_gap and combined_span <= max_span and len(combined_text) <= max_chars:
            prev[1] = max(prev[1], float(end))
            prev[2] = combined_text
        else:
            merged.append([float(start), float(end), str(text)])
    return merged


def _compact_cues(rows: list[list], duration: float) -> list[list]:
    """Ensure cue list stays within MAX_CUES and MAX_TRANSCRIPT_BYTES via progressive merging."""
    current = _merge_short_cues(rows)
    attempts = 0
    while current and attempts < 8:
        if len(current) <= MAX_CUES and len(encode_subtitle_document(current)) <= MAX_TRANSCRIPT_BYTES:
            break
        paired: list[list] = []
        i = 0
        while i < len(current):
            if i + 1 < len(current):
                a, b = current[i], current[i + 1]
                start = min(max(0.0, float(a[0])), duration)
                end = min(max(start, max(float(a[1]), float(b[1]))), duration)
                text = f"{a[2]} {b[2]}".strip()
                paired.append([round(start, 3), round(end, 3), text])
                i += 2
            else:
                paired.append(current[i])
                i += 1
        current = paired
        attempts += 1
    return current


def parse_json3_subtitles(raw_bytes: bytes, duration: float) -> list[list]:
    """Parse YouTube json3 caption data with clamping, short-cue merging, and budget compaction."""
    if not raw_bytes or not math.isfinite(duration) or duration <= 0:
        return []
    try:
        document = json.loads(raw_bytes)
    except (ValueError, RecursionError, UnicodeDecodeError):
        return []
    events = document.get("events") if isinstance(document, dict) else None
    if not isinstance(events, list):
        return []

    raw_events: list[tuple[float, float | None, str]] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        segs = event.get("segs")
        if not isinstance(segs, list):
            continue
        text_parts = [str(seg.get("utf8") or "") for seg in segs if isinstance(seg, dict)]
        text = " ".join("".join(text_parts).replace("\x00", "").split())
        if not text:
            continue
        t_start_ms = event.get("tStartMs")
        if type(t_start_ms) not in (int, float) or not math.isfinite(t_start_ms):
            continue
        start = float(t_start_ms) / 1000.0
        d_dur_ms = event.get("dDurationMs")
        end: float | None = None
        if type(d_dur_ms) in (int, float) and math.isfinite(d_dur_ms) and d_dur_ms > 0:
            end = start + float(d_dur_ms) / 1000.0
        raw_events.append((start, end, text))

    rows: list[list] = []
    previous_start = 0.0
    previous_text = ""
    for idx, (start, end, text) in enumerate(raw_events):
        if start >= duration:
            continue
        if end is None:
            if idx + 1 < len(raw_events) and raw_events[idx + 1][0] > start:
                end = raw_events[idx + 1][0]
            else:
                end = start + 3.0
        clamped_start = round(max(previous_start, min(start, duration)), 3)
        clamped_end = round(max(0.0, min(end, duration)), 3)
        if clamped_start >= duration or clamped_end <= clamped_start:
            continue
        if text == previous_text and rows and clamped_start - rows[-1][1] <= 0.5:
            rows[-1][1] = max(rows[-1][1], clamped_end)
            continue
        rows.append([clamped_start, clamped_end, text])
        previous_start = clamped_start
        previous_text = text

    if not rows:
        return []
    compacted = _compact_cues(rows, duration)
    try:
        return normalize_segments(compacted, duration, require_coverage=True)
    except ValueError:
        return []


def _parse_vtt_subtitles(raw_bytes: bytes, duration: float) -> list[list]:
    if not raw_bytes or not math.isfinite(duration) or duration <= 0:
        return []
    text = raw_bytes.decode("utf-8", errors="replace")
    rows = parse_webvtt(text, duration)
    if not rows:
        return []
    compacted = _compact_cues(rows, duration)
    try:
        return normalize_segments(compacted, duration, require_coverage=True)
    except ValueError:
        return []


def _fetch_platform_subtitles(ydl, info: dict, duration: float, *, use_proxy: bool) -> list[list] | None:
    candidates = select_subtitle_candidates(info)
    for url, ext in candidates:
        try:
            _validate_subtitle_url(url, use_proxy=use_proxy)
            with ydl.urlopen(url) as response:
                raw = response.read(MAX_SUBTITLE_RAW_BYTES + 1)
            if len(raw) > MAX_SUBTITLE_RAW_BYTES or not raw:
                continue
            if ext == "json3":
                cues = parse_json3_subtitles(raw, duration)
            else:
                cues = _parse_vtt_subtitles(raw, duration)
            if cues:
                return cues
        except Exception:
            continue
    return None


def _estimate_bytes(fmt: dict, duration: float) -> int | None:
    for key in ("filesize", "filesize_approx"):
        val = fmt.get(key)
        if isinstance(val, (int, float)) and math.isfinite(val) and val > 0:
            return int(val)
    tbr = fmt.get("tbr") or fmt.get("abr") or fmt.get("vbr")
    if isinstance(tbr, (int, float)) and math.isfinite(tbr) and tbr > 0 and duration > 0:
        return int(tbr * 1000.0 / 8.0 * duration)
    return None


def _audio_ext(fmt: dict) -> str | None:
    acodec = str(fmt.get("acodec") or "").lower()
    ext = str(fmt.get("ext") or "").lower()
    if acodec.startswith(("mp4a", "aac")):
        return "m4a"
    if acodec.startswith(("opus", "vorbis")):
        return "webm"
    if acodec and acodec != "none" and ext in ("m4a", "webm"):
        return ext
    return None


def _video_ext(fmt: dict) -> str | None:
    vcodec = str(fmt.get("vcodec") or "").lower()
    ext = str(fmt.get("ext") or "").lower()
    if not vcodec or vcodec == "none":
        return None
    if ext == "mp4" and vcodec.startswith(("avc", "h264", "hev", "hvc", "av01", "av1")):
        return "mp4"
    if ext == "webm" and vcodec.startswith(("vp9", "vp8", "av01", "av1")):
        return "webm"
    return None


def choose_mux_extension(video_fmt: dict, audio_fmt: dict) -> str:
    """Return 'mp4' only for MP4-compatible video+audio codecs; otherwise 'mkv'."""
    v_ext = _video_ext(video_fmt)
    a_ext = _audio_ext(audio_fmt)
    vcodec = str(video_fmt.get("vcodec") or "").lower()
    acodec = str(audio_fmt.get("acodec") or "").lower()
    if (
        v_ext == "mp4"
        and vcodec.startswith(("avc", "h264", "hev", "hvc"))
        and a_ext == "m4a"
        and acodec.startswith(("mp4a", "aac"))
    ):
        return "mp4"
    return "mkv"


def _select_audio_candidates(formats: list[dict], duration: float, max_bytes: int) -> list[dict]:
    audio_formats = [
        fmt for fmt in formats if fmt.get("vcodec") == "none" and _audio_ext(fmt) is not None
    ]
    fitting: list[dict] = []
    oversized: list[dict] = []
    for fmt in audio_formats:
        est = _estimate_bytes(fmt, duration)
        if est is not None and est > max_bytes:
            oversized.append(fmt)
        else:
            fitting.append(fmt)

    fitting.sort(
        key=lambda f: (
            _audio_ext(f) == "m4a",
            float(f.get("abr") or f.get("tbr") or 0),
        ),
        reverse=True,
    )
    oversized.sort(
        key=lambda f: (
            _estimate_bytes(f, duration) or float("inf"),
            float(f.get("abr") or f.get("tbr") or 0),
        )
    )
    return fitting + oversized


def _select_video_candidates(
    formats: list[dict],
    duration: float,
    max_bytes: int,
    *,
    reserve_audio_bytes: int = 0,
) -> list[dict]:
    budget = max(1, max_bytes - reserve_audio_bytes)
    video_formats = [fmt for fmt in formats if _video_ext(fmt) is not None]
    if not video_formats:
        return []

    def is_mp4_avc(fmt: dict) -> bool:
        return _video_ext(fmt) == "mp4" and str(fmt.get("vcodec") or "").lower().startswith(("avc", "h264"))

    fitting_le720: list[dict] = []
    oversized_le720: list[dict] = []
    gt720: list[dict] = []

    for fmt in video_formats:
        height = int(fmt.get("height") or 0)
        est = _estimate_bytes(fmt, duration)
        fits = est is None or est <= budget
        if 0 < height <= MAX_VISUAL_HEIGHT or height == 0:
            if fits:
                fitting_le720.append(fmt)
            else:
                oversized_le720.append(fmt)
        else:
            gt720.append(fmt)

    fitting_le720.sort(
        key=lambda f: (
            int(f.get("height") or 0),
            is_mp4_avc(f),
            float(f.get("tbr") or 0),
        ),
        reverse=True,
    )
    oversized_le720.sort(
        key=lambda f: (
            int(f.get("height") or 0),
            _estimate_bytes(f, duration) or float("inf"),
        )
    )
    gt720.sort(
        key=lambda f: (
            int(f.get("height") or 0),
            _estimate_bytes(f, duration) or float("inf"),
        )
    )
    return fitting_le720 + oversized_le720 + gt720


def validate_video_metadata(info: dict, *, max_duration: float) -> float:
    """Validate YouTube metadata for live status and duration constraints."""
    if not isinstance(info, dict):
        raise _failure("UNAVAILABLE")
    live_status = str(info.get("live_status") or "").lower()
    if info.get("is_live") is True or live_status in ("is_live", "is_upcoming", "post_live"):
        raise _failure("LIVE_UNSUPPORTED")
    raw_duration = info.get("duration")
    if not isinstance(raw_duration, (int, float)) or not math.isfinite(raw_duration) or raw_duration <= 0:
        raise _failure("NO_MEDIA")
    duration = float(raw_duration)
    if duration > max_duration:
        raise _failure("TOO_LONG")
    return duration


def _download_track(
    ydl,
    track: dict,
    target: Path,
    max_bytes: int,
    *,
    use_proxy: bool = False,
    checkpoint: Callable[[], bool] | None = None,
) -> int:
    from yt_dlp.networking.common import Request

    url = track.get("url") or ""
    _validate_cdn_url(url, use_proxy=use_proxy, resolve_dns=True)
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
                        raise _failure("NO_MEDIA")
                    start, last, length = map(int, match.groups())
                    if start != offset or last != min(end, length - 1) or expected not in (None, length):
                        raise _failure("NO_MEDIA")
                    if length <= 0 or length > max_bytes:
                        raise _failure("TOO_LARGE" if length > max_bytes else "NO_MEDIA")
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
                            raise _failure("NO_MEDIA") from None
                        if length <= 0 or length > max_bytes:
                            raise _failure("TOO_LARGE" if length > max_bytes else "NO_MEDIA")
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
                        # Streaming 200 response without Content-Length: enforce max_bytes while reading.
                        while True:
                            if checkpoint is not None and checkpoint() is False:
                                raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            offset += len(chunk)
                            if offset > max_bytes:
                                raise _failure("TOO_LARGE")
                            output.write(chunk)
                        if offset <= 0:
                            raise _failure("NO_MEDIA")
                        expected = offset
                else:
                    raise _failure("NO_MEDIA")
    return offset


def _download_any(
    ydl,
    candidates: list[dict],
    target: Path,
    max_bytes: int,
    *,
    use_proxy: bool = False,
    checkpoint: Callable[[], bool] | None = None,
) -> tuple[int, dict]:
    if not candidates:
        raise _failure("NO_MEDIA")
    last_error: Exception | None = None
    saw_too_large = False
    for track in candidates:
        target.unlink(missing_ok=True)
        try:
            written = _download_track(
                ydl,
                track,
                target,
                max_bytes,
                use_proxy=use_proxy,
                checkpoint=checkpoint,
            )
            return written, track
        except SourceError as exc:
            if exc.code == "IMPORT_CANCELLED":
                target.unlink(missing_ok=True)
                raise
            if exc.code == "YOUTUBE_TOO_LARGE":
                saw_too_large = True
            last_error = exc
        except Exception as exc:
            last_error = exc
    target.unlink(missing_ok=True)
    if saw_too_large:
        raise _failure("TOO_LARGE")
    if isinstance(last_error, SourceError):
        raise last_error
    raise _failure("UNAVAILABLE") from None


def _classify_download_error(exc: Exception) -> SourceError:
    msg = str(exc).lower()
    if any(
        token in msg
        for token in (
            "sign in to confirm",
            "not a bot",
            "private video",
            "members-only",
            "join this channel",
            "age-restricted",
            "confirm your age",
            "video unavailable",
            "has been removed",
            "copyright",
            "blocked",
            "not available in your country",
        )
    ):
        return _failure("RESTRICTED")
    if any(token in msg for token in ("live event will begin", "premieres in", "is live")):
        return _failure("LIVE_UNSUPPORTED")
    if "timed out" in msg or "timeout" in msg:
        return _failure("TIMEOUT")
    return _failure("UNAVAILABLE")


class _SilentLogger:
    def debug(self, _msg):
        pass

    def warning(self, _msg):
        pass

    def error(self, _msg):
        pass


class YouTubeProvider:
    platform = "youtube"
    display_name = "YouTube"

    def enabled(self) -> bool:
        settings = get_settings()
        return settings.url_import_enabled and settings.youtube_import_enabled

    def can_handle(self, url: str) -> bool:
        try:
            host = (urlsplit(url).hostname or "").lower().rstrip(".")
            return host in YOUTUBE_HOSTS
        except ValueError:
            return False

    def parse_url(self, url: str) -> ParsedSource:
        video_id = parse_youtube_url(url)
        canonical = f"https://www.youtube.com/watch?v={video_id}"
        return ParsedSource(
            platform=self.platform,
            canonical_url=canonical,
            display_name=f"youtube-{video_id}",
            meta={"video_id": video_id},
        )

    def fetch(
        self,
        parsed: ParsedSource,
        work_dir: Path,
        *,
        combine_visual: bool = False,
        checkpoint: Callable[[], bool] | None = None,
    ) -> FetchedSource:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError

        settings = get_settings()
        video_id = parsed.meta["video_id"]
        canonical_url = f"https://www.youtube.com/watch?v={video_id}"
        proxy = _normalized_proxy(settings.youtube_proxy)
        use_proxy = bool(proxy)
        cookie_copy = _prepare_cookies_copy(settings.youtube_cookies_file, work_dir)
        pot_url = (settings.youtube_pot_server_url or "").strip()

        options: dict = {
            "logger": _SilentLogger(),
            "cachedir": False,
            "socket_timeout": 20,
            "retries": 2,
            "fragment_retries": 2,
            "extractor_retries": 2,
            "noplaylist": True,
            "geo_bypass": False,
            "overwrites": True,
        }
        if proxy:
            options["proxy"] = proxy
        if cookie_copy:
            options["cookiefile"] = cookie_copy
        if pot_url:
            options["extractor_args"] = {
                "youtubepot-bgutilhttp": {"base_url": [pot_url]},
            }

        try:
            with YoutubeDL(options) as ydl:
                try:
                    info = ydl.extract_info(canonical_url, download=False, ie_key="Youtube")
                except DownloadError as exc:
                    raise _classify_download_error(exc) from None

                duration = validate_video_metadata(info, max_duration=settings.media_max_duration_seconds)
                title = info.get("title") if isinstance(info, dict) else None
                transcript = _fetch_platform_subtitles(ydl, info, duration, use_proxy=use_proxy)

                if not combine_visual and transcript:
                    return FetchedSource(
                        evidence_mode=PLATFORM_SUBTITLES,
                        duration_seconds=duration,
                        display_filename=build_display_filename(title, video_id, "json"),
                        media_path=None,
                        transcript=transcript,
                        has_audio=False,
                    )

                formats = [
                    fmt
                    for fmt in (info.get("formats") or [])
                    if isinstance(fmt, dict)
                    and fmt.get("protocol") in (None, "https")
                    and _permitted_cdn_url(fmt.get("url") or "", use_proxy=use_proxy)
                ]

                if not combine_visual:
                    audio_candidates = _select_audio_candidates(formats, duration, MAX_AUDIO_BYTES)
                    if not audio_candidates:
                        raise _failure("NO_AUDIO")
                    audio_target = work_dir / f"{video_id}.audio"
                    _written, chosen = _download_any(
                        ydl,
                        audio_candidates,
                        audio_target,
                        MAX_AUDIO_BYTES,
                        use_proxy=use_proxy,
                        checkpoint=checkpoint,
                    )
                    ext = _audio_ext(chosen) or "m4a"
                    final_target = work_dir / f"{video_id}.{ext}"
                    if final_target != audio_target:
                        shutil.move(str(audio_target), str(final_target))
                    return FetchedSource(
                        evidence_mode=AUDIO_ONLY,
                        duration_seconds=duration,
                        display_filename=build_display_filename(title, video_id, ext),
                        media_path=final_target,
                        transcript=None,
                        has_audio=True,
                    )

                # combine_visual=True
                combined_pool = [f for f in formats if _audio_ext(f) is not None and _video_ext(f) is not None]
                video_only_pool = [f for f in formats if f.get("acodec") in (None, "none") and _video_ext(f) is not None]
                audio_pool = _select_audio_candidates(formats, duration, MAX_AUDIO_BYTES)

                # Prefer adaptive video-only+audio when it offers a higher resolution (<= 720p) than progressive combined.
                combined_candidates = _select_video_candidates(combined_pool, duration, MAX_VISUAL_BYTES)
                best_combined_h = max((int(f.get("height") or 0) for f in combined_candidates), default=0)
                best_adaptive_h = max(
                    (int(f.get("height") or 0) for f in video_only_pool if int(f.get("height") or 0) <= MAX_VISUAL_HEIGHT),
                    default=0,
                )
                prefer_adaptive = bool(video_only_pool and best_adaptive_h > best_combined_h and (transcript or audio_pool))
                if combined_candidates and not prefer_adaptive:
                    tmp_combined = work_dir / f"{video_id}.combined"
                    try:
                        _written, chosen_c = _download_any(
                            ydl,
                            combined_candidates,
                            tmp_combined,
                            MAX_VISUAL_BYTES,
                            use_proxy=use_proxy,
                            checkpoint=checkpoint,
                        )
                        v_ext = _video_ext(chosen_c) or "mp4"
                        final_target = work_dir / f"{video_id}.{v_ext}"
                        shutil.move(str(tmp_combined), str(final_target))
                        return FetchedSource(
                            evidence_mode=FULL_MEDIA,
                            duration_seconds=duration,
                            display_filename=build_display_filename(title, video_id, v_ext),
                            media_path=final_target,
                            transcript=transcript,
                            has_audio=True,
                        )
                    except SourceError as exc:
                        tmp_combined.unlink(missing_ok=True)
                        if exc.code == "IMPORT_CANCELLED" or not video_only_pool:
                            raise

                reserve_audio = 0
                if not transcript and audio_pool:
                    est_audio = _estimate_bytes(audio_pool[0], duration)
                    reserve_audio = min(MAX_AUDIO_BYTES, est_audio or 8 * 1024 * 1024)

                video_candidates = _select_video_candidates(
                    video_only_pool or formats,
                    duration,
                    MAX_VISUAL_BYTES,
                    reserve_audio_bytes=reserve_audio,
                )
                if not video_candidates:
                    raise _failure("NO_MEDIA")

                video_tmp = work_dir / "video.part"
                video_bytes, chosen_video = _download_any(
                    ydl,
                    video_candidates,
                    video_tmp,
                    MAX_VISUAL_BYTES,
                    use_proxy=use_proxy,
                    checkpoint=checkpoint,
                )
                v_ext = _video_ext(chosen_video) or "mp4"
                video_named = work_dir / f"video.{v_ext}"
                shutil.move(str(video_tmp), str(video_named))

                if transcript or not audio_pool:
                    final_target = work_dir / f"{video_id}.{v_ext}"
                    shutil.move(str(video_named), str(final_target))
                    return FetchedSource(
                        evidence_mode=FULL_MEDIA,
                        duration_seconds=duration,
                        display_filename=build_display_filename(title, video_id, v_ext),
                        media_path=final_target,
                        transcript=transcript,
                        has_audio=False,
                    )

                audio_budget = min(MAX_AUDIO_BYTES, max(1, MAX_VISUAL_BYTES - video_bytes))
                audio_tmp = work_dir / "audio.part"
                _audio_bytes, chosen_audio = _download_any(
                    ydl,
                    audio_pool,
                    audio_tmp,
                    audio_budget,
                    use_proxy=use_proxy,
                    checkpoint=checkpoint,
                )
                a_ext = _audio_ext(chosen_audio) or "m4a"
                audio_named = work_dir / f"audio.{a_ext}"
                shutil.move(str(audio_tmp), str(audio_named))

                mux_ext = choose_mux_extension(chosen_video, chosen_audio)
                final_target = work_dir / f"{video_id}.{mux_ext}"
                run_media_command(
                    [
                        settings.ffmpeg_bin,
                        "-nostdin",
                        "-v",
                        "error",
                        "-xerror",
                        *SAFE_FORMAT_WHITELIST,
                        "-i",
                        str(video_named),
                        *SAFE_FORMAT_WHITELIST,
                        "-i",
                        str(audio_named),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c",
                        "copy",
                        "-y",
                        str(final_target),
                    ],
                    checkpoint=checkpoint,
                    capture_output=True,
                    check=True,
                    timeout=120.0,
                )
                video_named.unlink(missing_ok=True)
                audio_named.unlink(missing_ok=True)
                return FetchedSource(
                    evidence_mode=FULL_MEDIA,
                    duration_seconds=duration,
                    display_filename=build_display_filename(title, video_id, mux_ext),
                    media_path=final_target,
                    transcript=transcript,
                    has_audio=True,
                )
        except SourceError:
            raise
        except subprocess.CalledProcessError:
            raise _failure("NO_MEDIA") from None
        except Exception as exc:
            logger.warning("YouTube extraction failed: %s", type(exc).__name__)
            raise _failure("UNAVAILABLE") from None
