"""SourceProvider protocol, data contracts, and SSRF-safe URL/IP validation."""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
from pathlib import Path
import socket
from typing import Callable, Protocol
from urllib.parse import urlsplit

from app.core.errors import AppError

FULL_MEDIA = "FULL_MEDIA"
PLATFORM_SUBTITLES = "PLATFORM_SUBTITLES"
AUDIO_ONLY = "AUDIO_ONLY"
VALID_EVIDENCE_MODES = frozenset({FULL_MEDIA, PLATFORM_SUBTITLES, AUDIO_ONLY})

EVIDENCE_LABELS: dict[str, dict[str, str]] = {
    FULL_MEDIA: {
        "zh": "依据：完整媒体（结合画面）。",
        "en": "Evidence: full media, including visuals.",
    },
    PLATFORM_SUBTITLES: {
        "zh": "依据：平台字幕（未分析画面）。",
        "en": "Evidence: platform subtitles. Visuals were not analyzed.",
    },
    AUDIO_ONLY: {
        "zh": "依据：语音转写（未分析画面）。",
        "en": "Evidence: speech transcription. Visuals were not analyzed.",
    },
}


class SourceError(AppError):
    def __init__(self, code: str = "SOURCE_UNAVAILABLE", detail: str = "无法获取远程视频。", status: int = 422):
        super().__init__(code=code, detail=detail, status=status)


@dataclass(frozen=True)
class ParsedSource:
    platform: str
    canonical_url: str
    display_name: str
    meta: dict = field(default_factory=dict)


@dataclass(frozen=True)
class FetchedSource:
    evidence_mode: str
    duration_seconds: float
    display_filename: str
    media_path: Path | None = None
    transcript: list[list] | None = None
    has_audio: bool = False


class SourceProvider(Protocol):
    platform: str
    display_name: str

    def enabled(self) -> bool: ...

    def can_handle(self, url: str) -> bool: ...

    def parse_url(self, url: str) -> ParsedSource: ...

    def fetch(
        self,
        parsed: ParsedSource,
        work_dir: Path,
        *,
        combine_visual: bool = False,
        checkpoint: Callable[[], bool] | None = None,
        max_duration_seconds: float | None = None,
    ) -> FetchedSource: ...


def is_permitted_host(host: str, allowed_hosts: frozenset[str], allowed_suffixes: tuple[str, ...]) -> bool:
    normalized = (host or "").strip().lower().rstrip(".")
    if not normalized:
        return False
    if normalized in allowed_hosts:
        return True
    return any(normalized.endswith("." + suffix.lstrip(".").lower()) for suffix in allowed_suffixes)


def is_public_ip(ip_text: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return bool(ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_loopback and not ip.is_private and not ip.is_link_local)


def validate_public_https_url(
    url: str,
    *,
    allowed_hosts: frozenset[str] = frozenset(),
    allowed_suffixes: tuple[str, ...] = (),
    resolve_dns: bool = False,
    allow_high_ports: bool = False,
) -> str:
    """Validate HTTPS scheme, no userinfo, optional host/domain allowlist, and optional public IP resolution."""
    if not isinstance(url, str) or not url or any(ch.isspace() or not ch.isprintable() for ch in url):
        raise SourceError("SOURCE_URL_INVALID", "链接格式无效。", 422)
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise SourceError("SOURCE_URL_INVALID", "链接格式无效。", 422) from None
    host = (parsed.hostname or "").lower().rstrip(".")
    port_allowed = port in (None, 443) or (allow_high_ports and port is not None and 1024 <= port <= 65535)
    if (
        parsed.scheme != "https"
        or not host
        or not port_allowed
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise SourceError("SOURCE_URL_INVALID", "仅支持无凭据的 HTTPS 链接。", 422)
    if (allowed_hosts or allowed_suffixes) and not is_permitted_host(host, allowed_hosts, allowed_suffixes):
        raise SourceError("SOURCE_EGRESS_BLOCKED", "目标域名不在允许的白名单范围内。", 422)
    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
        except OSError:
            raise SourceError("SOURCE_UNAVAILABLE", "无法解析目标主机。", 503) from None
        addresses = {info[4][0] for info in infos}
        if not addresses or any(not is_public_ip(addr) for addr in addresses):
            raise SourceError("SOURCE_EGRESS_BLOCKED", "目标地址不安全，已拒绝访问。", 422)
    return url
