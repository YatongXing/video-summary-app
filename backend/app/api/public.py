"""Public runtime configuration endpoint."""

from __future__ import annotations

import re

from fastapi import APIRouter, Response

from app.core.config import get_settings
from app.media.formats import SUPPORTED_EXTENSIONS
from app.sources.registry import enabled_platforms

router = APIRouter()


@router.get("/config/public")
def public_config(response: Response):
    settings = get_settings()
    email = settings.support_email
    valid_email = len(email) <= 254 and bool(
        re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}", email)
    )
    platforms = enabled_platforms()
    response.headers["Cache-Control"] = "no-store"
    return {
        "support_email": email if valid_email else None,
        "url_import_enabled": bool(platforms),
        "enabled_platforms": platforms,
        "bilibili_import_enabled": any(p["id"] == "bilibili" for p in platforms),
        "youtube_import_enabled": any(p["id"] == "youtube" for p in platforms),
        "supported_extensions": list(SUPPORTED_EXTENSIONS),
        "max_upload_bytes": settings.media_max_bytes,
        "turnstile_enabled": settings.turnstile_enabled,
        "turnstile_site_key": settings.turnstile_site_key if settings.turnstile_enabled else "",
        "email_verification_required": settings.email_verification_required,
        "trial_credits_on_verify": settings.trial_credits_on_verify,
        "trial_max_duration_seconds": settings.trial_max_duration_seconds,
        "trial_max_upload_bytes": settings.trial_max_upload_bytes,
        "presigned_upload_enabled": settings.presigned_upload_enabled,
        "legacy_direct_upload_enabled": settings.legacy_direct_upload_enabled,
    }
