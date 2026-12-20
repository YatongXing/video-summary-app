"""Bilibili BV source provider using SSRF-safe allowlisted yt-dlp extraction."""

from __future__ import annotations

import http.client
import json
import logging
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

from app.core.config import get_settings
from app.media.exec import run_media_command
from app.media.formats import SAFE_FORMAT_WHITELIST
from app.media.subtitles import (
    MAX_TRANSCRIPT_BYTES,
    encode_subtitle_document,
    language_family,
    normalize_segments,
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

API_HOSTS = frozenset({"www.bilibili.com", "bilibili.com", "api.bilibili.com"})
CDN_SUFFIXES = ("bilivideo.com", "bilivideo.cn")
MAX_AUDIO_BYTES = 64 * 1024 * 1024
MAX_VISUAL_BYTES = 256 * 1024 * 1024
MAX_VIEW_METADATA_BYTES = 8 * 1024 * 1024
RANGE_BYTES = 4 * 1024 * 1024

_ERRORS = {
    "PART_MISMATCH": (422, "所选分 P 不存在或视频身份无法确认。"),
    "RESTRICTED": (422, "此视频无法匿名完整获取，请改用有权处理的本地文件。"),
    "TIMEOUT": (504, "Bilibili 下载超时。"),
    "NO_AUDIO": (422, "未找到独立音轨，请尝试勾选“结合画面”。"),
    "NO_MEDIA": (422, "没有可校验的完整音视频。"),
    "TOO_LARGE": (413, "Bilibili 视频超过导入大小上限。"),
    "UNAVAILABLE": (503, "Bilibili 下载暂不可用。"),
}


def _failure(code: str) -> SourceError:
    status, message = _ERRORS.get(code, _ERRORS["UNAVAILABLE"])
    return SourceError("BILIBILI_" + code, message, status)


def parse_bilibili_url(value: str) -> tuple[str, int]:
    if not isinstance(value, str) or any(not ch.isprintable() or ch.isspace() for ch in value):
        raise SourceError("BILIBILI_URL_INVALID", "请输入 HTTPS Bilibili BV 播放页链接和有效分 P。", 422)
    try:
        url = urlsplit(value)
        parts = parse_qs(url.query, keep_blank_values=True, max_num_fields=32).get("p", ["1"])
    except ValueError:
        raise SourceError("BILIBILI_URL_INVALID", "请输入 HTTPS Bilibili BV 播放页链接和有效分 P。", 422) from None
    match = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10})/?", url.path)
    if (
        url.scheme != "https"
        or (url.hostname or "").lower() not in ("bilibili.com", "www.bilibili.com")
        or url.port not in (None, 443)
        or url.username is not None
        or url.password is not None
        or not match
        or len(parts) != 1
        or not re.fullmatch(r"[1-9][0-9]{0,3}", parts[0])
    ):
        raise SourceError("BILIBILI_URL_INVALID", "请输入 HTTPS Bilibili BV 播放页链接和有效分 P。", 422)
    return match.group(1), int(parts[0])


def part_details(document: dict, bvid: str, part: int, *, max_duration: float = 7200) -> tuple[int, float]:
    if document.get("code") != 0:
        raise _failure("RESTRICTED" if document.get("code") in (-401, -403, -412, -352) else "PART_MISMATCH")
    data = document.get("data") or {}
    if data.get("bvid") != bvid:
        raise _failure("PART_MISMATCH")
    rights = data.get("rights") or {}
    if (
        any(rights.get(flag) for flag in ("is_stein_gate", "pay", "ugc_pay"))
        or data.get("is_upower_exclusive")
        or data.get("redirect_url")
    ):
        raise _failure("RESTRICTED")
    pages = [p for p in data.get("pages") or [] if p.get("page") == part]
    if len(pages) != 1 or not 0 < float(pages[0].get("duration", 0)) <= max_duration or not int(pages[0].get("cid", 0)) > 0:
        raise _failure("PART_MISMATCH")
    return int(pages[0]["cid"]), float(pages[0]["duration"])


def subtitle_candidates(manifest: dict) -> list[tuple[dict, str]]:
    if not isinstance(manifest, dict):
        return []
    if manifest.get("code") in (-101, -401, -403):
        return []
    if manifest.get("code") != 0:
        raise _failure("RESTRICTED" if manifest.get("code") in (-412, -429, -352) else "UNAVAILABLE")
    data = manifest.get("data") or {}
    if data.get("need_login_subtitle"):
        return []
    listing = data.get("subtitle") or {}
    tracks = [
        (t, language_family(t.get("lan")))
        for t in (listing.get("subtitles") or [])
        if isinstance(t, dict) and isinstance(t.get("subtitle_url"), str) and t["subtitle_url"]
    ]
    tracks = [(t, lang) for t, lang in tracks if lang]
    original_language = listing.get("original_lan") or listing.get("lan")
    declared = language_family(original_language)
    if original_language and not declared:
        return []
    if not declared and len({lang for _, lang in tracks}) != 1:
        return []
    return sorted(
        ((track, lang) for track, lang in tracks if not declared or lang == declared),
        key=lambda item: str(item[0].get("lan", "")).lower().startswith("ai-"),
    )


def _permitted_cdn_url(url: str, *, resolve_dns: bool = False) -> bool:
    try:
        validate_public_https_url(
            url,
            allowed_hosts=frozenset(),
            allowed_suffixes=CDN_SUFFIXES,
            resolve_dns=resolve_dns,
            allow_high_ports=True,
        )
        return True
    except SourceError:
        return False


def _read_json(ydl, url: str, limit: int = MAX_TRANSCRIPT_BYTES) -> tuple[dict | None, int]:
    validate_public_https_url(url, allowed_hosts=API_HOSTS, allowed_suffixes=CDN_SUFFIXES, resolve_dns=True)
    with ydl.urlopen(url) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        return None, len(raw)
    try:
        return json.loads(raw), len(raw)
    except (ValueError, RecursionError):
        return None, len(raw)


def _fetch_platform_subtitles(ydl, bvid: str, cid: int, duration: float) -> list[list] | None:
    try:
        manifest, _ = _read_json(ydl, f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={cid}")
        remaining = MAX_TRANSCRIPT_BYTES
        attempted: set[str] = set()
        for track, _language in subtitle_candidates(manifest or {}):
            if len(attempted) >= 2 or remaining <= 0:
                break
            url = track["subtitle_url"]
            if url.startswith("//"):
                url = "https:" + url
            if url in attempted:
                continue
            attempted.add(url)
            body, size = _read_json(ydl, url, remaining)
            remaining -= size
            if not isinstance(body, dict) or not isinstance(body.get("body"), list):
                continue
            try:
                rows = [[cue["from"], cue["to"], cue["content"]] for cue in body["body"]]
                cues = normalize_segments(rows, duration, require_coverage=True)
            except (KeyError, TypeError, ValueError):
                continue
            if len(encode_subtitle_document(cues)) <= MAX_TRANSCRIPT_BYTES:
                return cues
    except Exception:
        return None
    return None


def _download_track(ydl, track: dict, target: Path, max_bytes: int, checkpoint=None) -> int:
    from yt_dlp.networking.common import Request

    url = track.get("url") or ""
    validate_public_https_url(
        url,
        allowed_hosts=frozenset(),
        allowed_suffixes=CDN_SUFFIXES,
        resolve_dns=True,
        allow_high_ports=True,
    )
    headers = dict(track.get("http_headers") or {})
    headers["Accept-Encoding"] = "identity"
    offset = 0
    expected = None
    with target.open("xb") as output:
        while expected is None or offset < expected:
            if checkpoint is not None and checkpoint() is False:
                raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
            end = offset + RANGE_BYTES - 1 if expected is None else min(expected - 1, offset + RANGE_BYTES - 1)
            req_headers = {**headers, "Range": f"bytes={offset}-{end}"}
            with ydl.urlopen(Request(url, headers=req_headers)) as response:
                if response.status == 206:
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if match is None:
                        raise _failure("NO_MEDIA")
                    start, last, length = map(int, match.groups())
                    if start != offset or last != min(end, length - 1) or expected not in (None, length):
                        raise _failure("NO_MEDIA")
                    count = last - start + 1
                elif response.status == 200 and offset == 0:
                    length = count = int(response.headers.get("Content-Length", 0))
                else:
                    raise _failure("NO_MEDIA")
                if length <= 0 or length > max_bytes:
                    raise _failure("TOO_LARGE" if length > max_bytes else "NO_MEDIA")
                expected = length
                remaining = count
                while remaining:
                    if checkpoint is not None and checkpoint() is False:
                        raise SourceError("IMPORT_CANCELLED", "任务已取消。", 499)
                    chunk = response.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise http.client.IncompleteRead(b"", remaining)
                    output.write(chunk)
                    remaining -= len(chunk)
                    offset += len(chunk)
    return offset


def _candidate_tracks(primary: dict | None, formats: list[dict], predicate, sort_key, default_headers: dict) -> list[dict]:
    seen: set[str] = set()
    candidates: list[dict] = []
    for item in [primary, *sorted((f for f in formats if predicate(f)), key=sort_key, reverse=True)]:
        if not item:
            continue
        url = item.get("url")
        if not url or url in seen or not _permitted_cdn_url(url):
            continue
        seen.add(url)
        merged = {**default_headers, **(item.get("http_headers") or {})}
        candidates.append({**item, "http_headers": merged})
    return candidates


def _download_any(ydl, candidates: list[dict], target: Path, max_bytes: int, checkpoint=None) -> int:
    if not candidates:
        raise _failure("NO_MEDIA")
    last_error: Exception | None = None
    for track in candidates:
        target.unlink(missing_ok=True)
        try:
            return _download_track(ydl, track, target, max_bytes, checkpoint=checkpoint)
        except SourceError as exc:
            if exc.code in ("IMPORT_CANCELLED", "BILIBILI_TOO_LARGE"):
                raise
            last_error = exc
        except Exception as exc:
            last_error = exc
    target.unlink(missing_ok=True)
    if isinstance(last_error, SourceError):
        raise last_error
    raise _failure("UNAVAILABLE") from None


class _SilentLogger:
    def debug(self, _msg):
        pass

    def warning(self, _msg):
        pass

    def error(self, _msg):
        pass


class BilibiliProvider:
    platform = "bilibili"
    display_name = "Bilibili"

    def enabled(self) -> bool:
        settings = get_settings()
        return settings.url_import_enabled and settings.bilibili_import_enabled

    def can_handle(self, url: str) -> bool:
        try:
            host = (urlsplit(url).hostname or "").lower()
            return host in ("bilibili.com", "www.bilibili.com")
        except ValueError:
            return False

    def parse_url(self, url: str) -> ParsedSource:
        bvid, part = parse_bilibili_url(url)
        canonical = f"https://www.bilibili.com/video/{bvid}/?p={part}"
        return ParsedSource(
            platform=self.platform,
            canonical_url=canonical,
            display_name=f"{bvid}-p{part}",
            meta={"bvid": bvid, "part": part},
        )

    def fetch(
        self,
        parsed: ParsedSource,
        work_dir: Path,
        *,
        combine_visual: bool = False,
        checkpoint=None,
    ) -> FetchedSource:
        from yt_dlp import YoutubeDL
        from yt_dlp.extractor.bilibili import BiliBiliIE

        settings = get_settings()
        bvid = parsed.meta["bvid"]
        part = int(parsed.meta.get("part", 1))
        url = f"https://www.bilibili.com/video/{bvid}/?p={part}"

        options = {
            "logger": _SilentLogger(),
            "cachedir": False,
            "socket_timeout": 15,
            "retries": 2,
            "fragment_retries": 2,
            "extractor_retries": 2,
            "noplaylist": True,
            "geo_bypass": False,
            "overwrites": True,
        }
        try:
            with YoutubeDL(options, auto_init=False) as ydl:
                meta_url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
                view_doc, _ = _read_json(ydl, meta_url, MAX_VIEW_METADATA_BYTES)
                if not view_doc:
                    raise _failure("UNAVAILABLE")
                cid, duration = part_details(view_doc, bvid, part, max_duration=settings.media_max_duration_seconds)

                class VerifiedPart(BiliBiliIE):
                    verified = False

                    def _download_playinfo(self, video, selected_cid, headers=None, query=None, fatal=True):
                        if video != bvid or selected_cid != cid:
                            raise _failure("PART_MISMATCH")
                        result = super()._download_playinfo(video, selected_cid, headers, query=None, fatal=True)
                        if not result or result.get("is_preview") or any(
                            "试看" in str(name) for name in (result.get("accept_description") or [])
                        ):
                            raise _failure("RESTRICTED")
                        self.verified = True
                        return result

                    def extract_subtitles(self, *_args, **_kwargs):
                        return {}

                    def _get_chapters(self, *_args):
                        return None

                extractor = VerifiedPart(ydl)
                info = extractor.extract(url)
                if not extractor.verified:
                    raise _failure("PART_MISMATCH")

                formats = [
                    fmt
                    for fmt in (info.get("formats") or [])
                    if fmt.get("protocol") in (None, "https") and _permitted_cdn_url(fmt.get("url") or "")
                ]
                info["formats"] = formats
                transcript = _fetch_platform_subtitles(ydl, bvid, cid, duration)

                if not combine_visual and transcript:
                    return FetchedSource(
                        evidence_mode=PLATFORM_SUBTITLES,
                        duration_seconds=duration,
                        display_filename=f"{bvid}-p{part}.json",
                        media_path=None,
                        transcript=transcript,
                        has_audio=False,
                    )

                if not combine_visual:
                    audio_formats = [
                        f for f in formats if f.get("vcodec") == "none" and (f.get("acodec") or "").startswith("mp4a")
                    ]
                    if not audio_formats:
                        raise _failure("NO_AUDIO")
                    audio_headers = {"Referer": url}
                    candidates = _candidate_tracks(
                        None,
                        audio_formats,
                        lambda _f: True,
                        lambda f: (urlsplit(f.get("url") or "").port in (None, 443), f.get("abr") or 0, f.get("tbr") or 0),
                        audio_headers,
                    )
                    target = work_dir / f"{bvid}-p{part}.m4a"
                    _download_any(ydl, candidates, target, MAX_AUDIO_BYTES, checkpoint=checkpoint)
                    return FetchedSource(
                        evidence_mode=AUDIO_ONLY,
                        duration_seconds=duration,
                        display_filename=f"{bvid}-p{part}.m4a",
                        media_path=target,
                        transcript=None,
                        has_audio=True,
                    )

                # combine_visual=True: download video (and audio if no platform subtitle) and mux.
                video_formats = [
                    f for f in formats if (f.get("vcodec") or "").startswith("avc") and f.get("ext") == "mp4"
                ]
                if not video_formats:
                    video_formats = [f for f in formats if f.get("vcodec") not in (None, "none")]
                if not video_formats:
                    raise _failure("NO_MEDIA")
                default_headers = {"Referer": url}
                video_only_formats = [f for f in video_formats if f.get("acodec") in (None, "none")]
                combined_formats = [f for f in video_formats if f.get("acodec") not in (None, "none")]
                target = work_dir / f"{bvid}-p{part}.mp4"

                if combined_formats and not (video_only_formats and not transcript):
                    candidates = _candidate_tracks(
                        None,
                        combined_formats,
                        lambda _f: True,
                        lambda f: (f.get("height") or 0, f.get("tbr") or 0),
                        default_headers,
                    )
                    _download_any(ydl, candidates, target, MAX_VISUAL_BYTES, checkpoint=checkpoint)
                    return FetchedSource(
                        evidence_mode=FULL_MEDIA,
                        duration_seconds=duration,
                        display_filename=f"{bvid}-p{part}.mp4",
                        media_path=target,
                        transcript=transcript,
                        has_audio=True,
                    )

                video_tmp = work_dir / "video.mp4"
                video_candidates = _candidate_tracks(
                    None,
                    video_only_formats or video_formats,
                    lambda _f: True,
                    lambda f: (f.get("height") or 0, f.get("tbr") or 0),
                    default_headers,
                )
                video_bytes = _download_any(ydl, video_candidates, video_tmp, MAX_VISUAL_BYTES, checkpoint=checkpoint)

                audio_formats = [
                    f for f in formats if f.get("vcodec") == "none" and (f.get("acodec") or "").startswith("mp4a")
                ]
                if transcript or not audio_formats:
                    shutil.move(str(video_tmp), str(target))
                    return FetchedSource(
                        evidence_mode=FULL_MEDIA,
                        duration_seconds=duration,
                        display_filename=f"{bvid}-p{part}.mp4",
                        media_path=target,
                        transcript=transcript,
                        has_audio=False,
                    )

                audio_tmp = work_dir / "audio.m4a"
                audio_candidates = _candidate_tracks(
                    None,
                    audio_formats,
                    lambda _f: True,
                    lambda f: (urlsplit(f.get("url") or "").port in (None, 443), f.get("abr") or 0, f.get("tbr") or 0),
                    default_headers,
                )
                _download_any(
                    ydl,
                    audio_candidates,
                    audio_tmp,
                    min(MAX_AUDIO_BYTES, max(1, MAX_VISUAL_BYTES - video_bytes)),
                    checkpoint=checkpoint,
                )
                run_media_command(
                    [
                        settings.ffmpeg_bin,
                        "-nostdin",
                        "-v",
                        "error",
                        "-xerror",
                        *SAFE_FORMAT_WHITELIST,
                        "-i",
                        str(video_tmp),
                        *SAFE_FORMAT_WHITELIST,
                        "-i",
                        str(audio_tmp),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a:0",
                        "-c",
                        "copy",
                        "-y",
                        str(target),
                    ],
                    checkpoint=checkpoint,
                    capture_output=True,
                    check=True,
                    timeout=120.0,
                )
                video_tmp.unlink(missing_ok=True)
                audio_tmp.unlink(missing_ok=True)
                return FetchedSource(
                    evidence_mode=FULL_MEDIA,
                    duration_seconds=duration,
                    display_filename=f"{bvid}-p{part}.mp4",
                    media_path=target,
                    transcript=transcript,
                    has_audio=True,
                )
        except SourceError:
            raise
        except subprocess.CalledProcessError:
            raise _failure("NO_MEDIA") from None
        except Exception as exc:
            logger.warning("Bilibili extraction failed: %s", type(exc).__name__)
            raise _failure("UNAVAILABLE") from None
