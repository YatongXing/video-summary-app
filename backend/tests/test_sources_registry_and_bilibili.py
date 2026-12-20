"""Unit tests for pluggable SourceProvider registry, SSRF protection, and Bilibili provider."""

from pathlib import Path

import pytest

from app.core import config
from app.sources import base, bilibili, registry


def test_ssrf_url_validation():
    assert base.validate_public_https_url(
        "https://www.bilibili.com/video/BV1xx411c7mD/",
        allowed_hosts=bilibili.API_HOSTS,
        allowed_suffixes=bilibili.CDN_SUFFIXES,
    )
    assert base.is_public_ip("1.1.1.1") is True
    assert base.is_public_ip("127.0.0.1") is False
    assert base.is_public_ip("10.0.0.1") is False
    assert base.is_public_ip("192.168.1.5") is False
    assert base.is_public_ip("169.254.169.254") is False

    with pytest.raises(base.SourceError):
        base.validate_public_https_url("http://www.bilibili.com/video/BV1xx411c7mD/")
    with pytest.raises(base.SourceError):
        base.validate_public_https_url("https://user:pass@www.bilibili.com/video/BV1xx411c7mD/")
    with pytest.raises(base.SourceError):
        base.validate_public_https_url(
            "https://evil.example/video",
            allowed_hosts=bilibili.API_HOSTS,
            allowed_suffixes=bilibili.CDN_SUFFIXES,
        )

    mcdn_url = "https://xy36x152x200x57xy.mcdn.bilivideo.cn:8082/upgcxcode/12/34/test.m4s"
    with pytest.raises(base.SourceError):
        base.validate_public_https_url(mcdn_url, allowed_suffixes=bilibili.CDN_SUFFIXES)
    assert base.validate_public_https_url(
        mcdn_url,
        allowed_suffixes=bilibili.CDN_SUFFIXES,
        allow_high_ports=True,
    ) == mcdn_url
    with pytest.raises(base.SourceError):
        base.validate_public_https_url(
            "https://xy36x152x200x57xy.mcdn.bilivideo.cn:22/test",
            allowed_suffixes=bilibili.CDN_SUFFIXES,
            allow_high_ports=True,
        )
    with pytest.raises(base.SourceError):
        base.validate_public_https_url(
            "https://evil.example:8082/test",
            allowed_suffixes=bilibili.CDN_SUFFIXES,
            allow_high_ports=True,
        )
    assert bilibili._permitted_cdn_url(mcdn_url) is True
    assert bilibili._permitted_cdn_url("https://api.bilibili.com:8082/x/test") is False
    assert bilibili._permitted_cdn_url("https://evil.example:8082/x/test") is False


def test_bilibili_url_and_metadata_parsing():
    bvid, part = bilibili.parse_bilibili_url("https://www.bilibili.com/video/BV1xx411c7mD/?p=2")
    assert bvid == "BV1xx411c7mD"
    assert part == 2

    with pytest.raises(base.SourceError):
        bilibili.parse_bilibili_url("https://www.bilibili.com/video/invalid/")

    doc = {
        "code": 0,
        "data": {
            "bvid": "BV1xx411c7mD",
            "rights": {},
            "pages": [{"page": 1, "cid": 12345, "duration": 180}],
        },
    }
    assert bilibili.part_details(doc, "BV1xx411c7mD", 1) == (12345, 180.0)


def test_pluggable_provider_registration(monkeypatch):
    config.reset_settings_cache()
    monkeypatch.setenv("URL_IMPORT_ENABLED", "true")

    class DummyYouTubeProvider:
        platform = "youtube-test"
        display_name = "YouTube"

        def enabled(self) -> bool:
            return True

        def can_handle(self, url: str) -> bool:
            return "youtube.com/" in url

        def parse_url(self, url: str) -> base.ParsedSource:
            return base.ParsedSource(platform=self.platform, canonical_url=url, display_name="yt-demo", meta={"raw": url})

        def fetch(self, parsed: base.ParsedSource, work_dir: Path, *, combine_visual: bool = False, checkpoint=None):
            raise NotImplementedError

    registry.register_provider(DummyYouTubeProvider())
    try:
        provider, parsed = registry.resolve_url("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert provider.platform == "youtube-test"
        assert parsed.display_name == "yt-demo"
    finally:
        registry._PROVIDERS.pop("youtube-test", None)
        config.reset_settings_cache()
