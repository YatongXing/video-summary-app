"""Unit tests for the YouTube SourceProvider."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import types

import pytest

from app.core import config
from app.media import subtitles
from app.sources import base, registry, youtube


class _FakeResponse:
    def __init__(self, data: bytes, *, status: int = 200, headers: dict | None = None):
        self._data = data
        self._pos = 0
        self.status = status
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            chunk = self._data[self._pos :]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk


class _FakeYdl:
    def __init__(self, handler):
        self._handler = handler

    def urlopen(self, req):
        return self._handler(req)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtube.com/watch?v=dQw4w9WgXcQ&list=PL123456&t=42s", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://youtu.be/dQw4w9WgXcQ/?si=abcdef", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/live/dQw4w9WgXcQ/", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/embed/dQw4w9WgXcQ", "dQw4w9WgXcQ"),
    ],
)
def test_parse_youtube_url_valid(url: str, expected: str):
    assert youtube.parse_youtube_url(url) == expected
    provider = youtube.YouTubeProvider()
    assert provider.can_handle(url) is True
    parsed = provider.parse_url(url)
    assert parsed.platform == "youtube"
    assert parsed.canonical_url == f"https://www.youtube.com/watch?v={expected}"
    assert parsed.display_name == f"youtube-{expected}"
    assert parsed.meta == {"video_id": expected}


@pytest.mark.parametrize(
    "url,code",
    [
        ("http://www.youtube.com/watch?v=dQw4w9WgXcQ", "YOUTUBE_URL_INVALID"),
        ("https://user:pass@www.youtube.com/watch?v=dQw4w9WgXcQ", "YOUTUBE_URL_INVALID"),
        ("https://www.youtube.com:8443/watch?v=dQw4w9WgXcQ", "YOUTUBE_URL_INVALID"),
        ("https://www.youtube.com/playlist?list=PL123456", "YOUTUBE_PLAYLIST_UNSUPPORTED"),
        ("https://www.youtube.com/watch?v=short", "YOUTUBE_URL_INVALID"),
        ("https://www.youtube.com/watch?list=PL123456", "YOUTUBE_URL_INVALID"),
        ("https://www.youtube.com/channel/UC123456", "YOUTUBE_URL_INVALID"),
        ("https://evil.example/watch?v=dQw4w9WgXcQ", "YOUTUBE_URL_INVALID"),
    ],
)
def test_parse_youtube_url_invalid(url: str, code: str):
    with pytest.raises(base.SourceError) as exc_info:
        youtube.parse_youtube_url(url)
    assert exc_info.value.code == code


def test_registry_resolves_builtin_youtube(monkeypatch):
    config.reset_settings_cache()
    monkeypatch.setenv("URL_IMPORT_ENABLED", "true")
    monkeypatch.setenv("YOUTUBE_IMPORT_ENABLED", "true")
    provider, parsed = registry.resolve_url("https://music.youtube.com/watch?v=dQw4w9WgXcQ")
    assert provider.platform == "youtube"
    assert parsed.meta["video_id"] == "dQw4w9WgXcQ"
    config.reset_settings_cache()


def test_build_display_filename_sanitizes_and_truncates():
    name = youtube.build_display_filename('  A/B\\C:D*E?"F<G>|H\x00  ', "dQw4w9WgXcQ", "mp4")
    assert name == "A B C D E F G H [dQw4w9WgXcQ].mp4"
    assert "/" not in name and "\\" not in name and ":" not in name

    long_title = "字" * 250
    truncated = youtube.build_display_filename(long_title, "dQw4w9WgXcQ", "mkv")
    assert len(truncated) <= youtube.MAX_DISPLAY_FILENAME_CHARS
    assert truncated.endswith(" [dQw4w9WgXcQ].mkv")

    assert youtube.build_display_filename("///   ", "dQw4w9WgXcQ", "m4a") == "youtube-dQw4w9WgXcQ.m4a"


def test_ssrf_direct_vs_proxy_mode(monkeypatch):
    import socket

    cdn_url = "https://rr1---sn-abc.googlevideo.com:443/videoplayback?id=1"
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("198.18.0.5", 443))],
    )
    # Direct mode rejects non-public / fake-IP DNS resolution.
    with pytest.raises(base.SourceError) as exc_info:
        youtube._validate_cdn_url(cdn_url, use_proxy=False, resolve_dns=True)
    assert exc_info.value.code == "SOURCE_EGRESS_BLOCKED"

    # Proxy mode skips local DNS check while still enforcing HTTPS + allowlist.
    assert youtube._validate_cdn_url(cdn_url, use_proxy=True, resolve_dns=True) == cdn_url
    with pytest.raises(base.SourceError):
        youtube._validate_cdn_url("https://evil.example/videoplayback", use_proxy=True, resolve_dns=True)
    with pytest.raises(base.SourceError):
        youtube._validate_subtitle_url("https://evil.example/api/timedtext", use_proxy=True)


def test_prepare_cookies_copy(tmp_path: Path):
    src = tmp_path / "ro-cookies.txt"
    src.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    work_dir = tmp_path / "task-work"
    work_dir.mkdir()

    copied = youtube._prepare_cookies_copy(str(src), work_dir)
    assert copied is not None
    copied_path = Path(copied)
    assert copied_path != src
    assert copied_path.parent == work_dir
    assert copied_path.read_text(encoding="utf-8") == "# Netscape HTTP Cookie File\n"
    assert youtube._prepare_cookies_copy(str(tmp_path / "missing.txt"), work_dir) is None


def test_parse_json3_subtitles_merge_clamp_and_compact():
    duration = 100.0
    doc = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 4000, "segs": [{"utf8": "Hello"}]},
            {"tStartMs": 4100, "dDurationMs": 4000, "segs": [{"utf8": "world"}]},
            {"tStartMs": 25000, "dDurationMs": 15000, "segs": [{"utf8": "Middle part"}]},
            {"tStartMs": 90000, "dDurationMs": 17000, "segs": [{"utf8": "Ending past duration"}]},
            {"tStartMs": 105000, "dDurationMs": 3000, "segs": [{"utf8": "Out of range"}]},
        ]
    }
    cues = youtube.parse_json3_subtitles(json.dumps(doc).encode("utf-8"), duration)
    assert cues
    assert cues[0][2] == "Hello world"
    assert cues[-1][1] == duration
    assert all(0 <= s < e <= duration for s, e, _ in cues)

    # Simulate > 6000 fine-grained cues across a 2-hour video.
    long_duration = 7200.0
    events = [
        {"tStartMs": idx * 1000, "dDurationMs": 950, "segs": [{"utf8": f"word{idx}"}]}
        for idx in range(7000)
    ]
    long_cues = youtube.parse_json3_subtitles(json.dumps({"events": events}).encode("utf-8"), long_duration)
    assert long_cues
    assert len(long_cues) <= subtitles.MAX_CUES
    assert long_cues[-1][1] <= long_duration


def test_select_subtitle_candidates_priority():
    info = {
        "language": "ja",
        "subtitles": {
            "en": [{"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=en&fmt=vtt"}],
            "ja": [
                {"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?lang=ja&fmt=vtt"},
                {"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja&fmt=json3"},
            ],
        },
        "automatic_captions": {
            "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en&tlang=en&fmt=json3"}],
            "ja-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ja-orig&fmt=json3"}],
        },
    }
    selected = youtube.select_subtitle_candidates(info)
    assert selected[0] == ("https://www.youtube.com/api/timedtext?lang=ja&fmt=json3", "json3")
    assert selected[1] == ("https://www.youtube.com/api/timedtext?lang=ja&fmt=vtt", "vtt")
    assert all("tlang=" not in url for url, _ in selected)

    # Auto-only multilingual video keeps -orig and skips auto-translated tracks.
    auto_only = {
        "language": "ko",
        "subtitles": {},
        "automatic_captions": {
            "zh-Hans": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko&tlang=zh-Hans&fmt=json3"}],
            "ko-orig": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=ko-orig&fmt=json3"}],
        },
    }
    auto_selected = youtube.select_subtitle_candidates(auto_only)
    assert auto_selected == [("https://www.youtube.com/api/timedtext?lang=ko-orig&fmt=json3", "json3")]


def test_format_selection_fallback_and_mux_container():
    video_formats = [
        {"url": "https://r1.googlevideo.com/v1080", "height": 1080, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "filesize": 120 * 1024 * 1024},
        {"url": "https://r1.googlevideo.com/v720", "height": 720, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "filesize": 280 * 1024 * 1024},
        {"url": "https://r1.googlevideo.com/v480", "height": 480, "ext": "mp4", "vcodec": "avc1", "acodec": "none", "filesize": 90 * 1024 * 1024},
        {"url": "https://r1.googlevideo.com/v360", "height": 360, "ext": "webm", "vcodec": "vp9", "acodec": "none", "filesize": 40 * 1024 * 1024},
    ]
    ranked = youtube._select_video_candidates(video_formats, 600.0, youtube.MAX_VISUAL_BYTES)
    assert ranked[0]["height"] == 480
    assert ranked[1]["height"] == 360

    assert youtube.choose_mux_extension({"ext": "mp4", "vcodec": "avc1.64001f"}, {"ext": "m4a", "acodec": "mp4a.40.2"}) == "mp4"
    assert youtube.choose_mux_extension({"ext": "webm", "vcodec": "vp9"}, {"ext": "webm", "acodec": "opus"}) == "mkv"
    assert youtube.choose_mux_extension({"ext": "mp4", "vcodec": "av01.0.05M.08"}, {"ext": "webm", "acodec": "opus"}) == "mkv"


def _ensure_fake_request(monkeypatch):
    try:
        import yt_dlp.networking.common  # noqa: F401
        return
    except ImportError:
        pass

    class FakeRequest:
        def __init__(self, url, headers=None):
            self.url = url
            self.headers = headers or {}

    fake_yt_dlp = types.ModuleType("yt_dlp")
    fake_net = types.ModuleType("yt_dlp.networking")
    fake_net_common = types.ModuleType("yt_dlp.networking.common")
    fake_net_common.Request = FakeRequest
    monkeypatch.setitem(sys.modules, "yt_dlp", fake_yt_dlp)
    monkeypatch.setitem(sys.modules, "yt_dlp.networking", fake_net)
    monkeypatch.setitem(sys.modules, "yt_dlp.networking.common", fake_net_common)


def test_download_track_and_fallback(tmp_path: Path, monkeypatch):
    import socket

    _ensure_fake_request(monkeypatch)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_args, **_kwargs: [(None, None, None, None, ("142.250.190.14", 443))],
    )

    # 200 without Content-Length streaming succeeds within limit and rejects over limit.
    target = tmp_path / "stream.bin"
    payload = b"hello world" * 10
    ydl = _FakeYdl(lambda _req: _FakeResponse(payload, status=200, headers={}))
    written = youtube.download_any(
        ydl,
        [{"url": "https://r1.googlevideo.com/v1"}],
        target,
        len(payload),
        validate_url=lambda u: youtube._validate_cdn_url(u, resolve_dns=True),
        error_factory=youtube._failure,
        too_large_code="YOUTUBE_TOO_LARGE",
    )[0]
    assert written == len(payload)
    assert target.read_bytes() == payload

    target_over = tmp_path / "over.bin"
    with pytest.raises(base.SourceError) as exc_info:
        youtube.download_any(
            ydl,
            [{"url": "https://r1.googlevideo.com/v1"}],
            target_over,
            len(payload) - 1,
            validate_url=lambda u: youtube._validate_cdn_url(u, resolve_dns=True),
            error_factory=youtube._failure,
            too_large_code="YOUTUBE_TOO_LARGE",
        )
    assert exc_info.value.code == "YOUTUBE_TOO_LARGE"

    # _download_any falls back to smaller candidate when first returns TOO_LARGE.
    candidates = [
        {"url": "https://r1.googlevideo.com/big", "height": 720},
        {"url": "https://r1.googlevideo.com/small", "height": 480},
    ]

    def handler(req):
        if "big" in req.url:
            return _FakeResponse(b"x" * 20, status=200, headers={"Content-Length": "20"})
        return _FakeResponse(b"ok-bytes", status=206, headers={"Content-Range": "bytes 0-7/8"})

    fallback_target = tmp_path / "fallback.bin"
    size, chosen = youtube._download_any(_FakeYdl(handler), candidates, fallback_target, 10)
    assert size == 8
    assert chosen["height"] == 480
    assert fallback_target.read_bytes() == b"ok-bytes"


def test_validate_video_metadata():
    assert youtube.validate_video_metadata({"duration": 120, "live_status": "was_live"}, max_duration=7200) == 120.0
    with pytest.raises(base.SourceError) as live_err:
        youtube.validate_video_metadata({"duration": 120, "is_live": True}, max_duration=7200)
    assert live_err.value.code == "YOUTUBE_LIVE_UNSUPPORTED"
    with pytest.raises(base.SourceError) as upcoming_err:
        youtube.validate_video_metadata({"duration": 120, "live_status": "is_upcoming"}, max_duration=7200)
    assert upcoming_err.value.code == "YOUTUBE_LIVE_UNSUPPORTED"
    with pytest.raises(base.SourceError) as long_err:
        youtube.validate_video_metadata({"duration": 9000}, max_duration=7200)
    assert long_err.value.code == "YOUTUBE_TOO_LONG"


def test_fetch_passes_proxy_cookies_copy_pot_and_ie_key(tmp_path: Path, monkeypatch):
    cookie_src = tmp_path / "mounted-cookies.txt"
    cookie_src.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    work_dir = tmp_path / "work"
    work_dir.mkdir()

    monkeypatch.setenv("YOUTUBE_PROXY", "socks5h://host.docker.internal:7890")
    monkeypatch.setenv("YOUTUBE_COOKIES_FILE", str(cookie_src))
    monkeypatch.setenv("YOUTUBE_POT_SERVER_URL", "http://pot-provider:4416")
    config.reset_settings_cache()

    captured: dict = {}

    class FakeDownloadError(Exception):
        pass

    class FakeRequest:
        def __init__(self, url, headers=None):
            self.url = url
            self.headers = headers or {}

    class FakeYoutubeDL:
        def __init__(self, options):
            captured["options"] = options

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, url, download=False, ie_key=None):
            captured["extract"] = (url, download, ie_key)
            return {
                "title": "Sample: Video/Title",
                "duration": 100,
                "language": "en",
                "subtitles": {
                    "en": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?lang=en&fmt=json3"}],
                },
                "formats": [],
            }

        def urlopen(self, _url):
            sub = json.dumps({
                "events": [
                    {"tStartMs": 0, "dDurationMs": 30000, "segs": [{"utf8": "Intro text"}]},
                    {"tStartMs": 35000, "dDurationMs": 50000, "segs": [{"utf8": "Main content"}]},
                ]
            }).encode("utf-8")
            return _FakeResponse(sub, status=200)

    fake_yt_dlp = types.ModuleType("yt_dlp")
    fake_yt_dlp.YoutubeDL = FakeYoutubeDL
    fake_utils = types.ModuleType("yt_dlp.utils")
    fake_utils.DownloadError = FakeDownloadError
    fake_net = types.ModuleType("yt_dlp.networking")
    fake_net_common = types.ModuleType("yt_dlp.networking.common")
    fake_net_common.Request = FakeRequest

    monkeypatch.setitem(sys.modules, "yt_dlp", fake_yt_dlp)
    monkeypatch.setitem(sys.modules, "yt_dlp.utils", fake_utils)
    monkeypatch.setitem(sys.modules, "yt_dlp.networking", fake_net)
    monkeypatch.setitem(sys.modules, "yt_dlp.networking.common", fake_net_common)

    try:
        provider = youtube.YouTubeProvider()
        parsed = provider.parse_url("https://youtu.be/dQw4w9WgXcQ")
        fetched = provider.fetch(parsed, work_dir, combine_visual=False)
    finally:
        config.reset_settings_cache()

    assert fetched.evidence_mode == base.PLATFORM_SUBTITLES
    assert fetched.display_filename == "Sample Video Title [dQw4w9WgXcQ].json"
    assert fetched.media_path is None
    assert fetched.transcript
    assert captured["extract"] == ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", False, "Youtube")
    assert captured["options"]["proxy"] == "socks5h://host.docker.internal:7890"
    assert captured["options"]["extractor_args"] == {
        "youtubepot-bgutilhttp": {"base_url": ["http://pot-provider:4416"]},
    }
    cookie_arg = Path(captured["options"]["cookiefile"])
    assert cookie_arg != cookie_src
    assert cookie_arg.parent == work_dir
