"""Pluggable SourceProvider registry for URL video imports."""

from __future__ import annotations

from app.core.config import get_settings
from app.sources.base import ParsedSource, SourceError, SourceProvider

_PROVIDERS: dict[str, SourceProvider] = {}
_INITIALIZED = False


def register_provider(provider: SourceProvider) -> None:
    key = provider.platform.strip().lower()
    if not key:
        raise ValueError("Provider platform must be non-empty")
    _PROVIDERS[key] = provider


def _ensure_defaults() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    _INITIALIZED = True
    from app.sources.bilibili import BilibiliProvider
    from app.sources.youtube import YouTubeProvider

    if "bilibili" not in _PROVIDERS:
        register_provider(BilibiliProvider())
    if "youtube" not in _PROVIDERS:
        register_provider(YouTubeProvider())


def get_provider(platform: str) -> SourceProvider | None:
    _ensure_defaults()
    return _PROVIDERS.get((platform or "").strip().lower())


def registered_providers() -> list[SourceProvider]:
    _ensure_defaults()
    return list(_PROVIDERS.values())


def enabled_platforms() -> list[dict[str, str]]:
    _ensure_defaults()
    if not get_settings().url_import_enabled:
        return []
    return [
        {"id": provider.platform, "name": provider.display_name}
        for provider in _PROVIDERS.values()
        if provider.enabled()
    ]


def url_import_enabled() -> bool:
    return bool(enabled_platforms())


def resolve_url(url: str) -> tuple[SourceProvider, ParsedSource]:
    """Match a submitted URL to an enabled provider and parse its canonical source."""
    _ensure_defaults()
    if not get_settings().url_import_enabled:
        raise SourceError("URL_IMPORT_DISABLED", "远程链接导入功能已关闭。", 404)
    cleaned = (url or "").strip()
    if not cleaned:
        raise SourceError("SOURCE_URL_INVALID", "请输入有效的视频链接。", 422)
    for provider in _PROVIDERS.values():
        if provider.can_handle(cleaned):
            if not provider.enabled():
                raise SourceError("PLATFORM_DISABLED", f"{provider.display_name} 导入已关闭。", 404)
            return provider, provider.parse_url(cleaned)
    supported = "、".join(p.display_name for p in _PROVIDERS.values() if p.enabled()) or "暂无"
    raise SourceError(
        "UNSUPPORTED_PLATFORM",
        f"暂不支持该链接平台。当前支持：{supported}。",
        422,
    )
