"""Public runtime configuration endpoint."""

from __future__ import annotations

import re

from fastapi import APIRouter, Response

from app.ai.asr.base import available_asr_models, default_asr_model_id
from app.ai.models.registry import available_models, default_model_id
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
        "default_model": default_model_id(),
        "available_models": available_models(),
        "default_asr_model": default_asr_model_id(),
        "available_asr_models": available_asr_models(),
        "url_import_enabled": bool(platforms),
        "enabled_platforms": platforms,
        "bilibili_import_enabled": any(p["id"] == "bilibili" for p in platforms),
        "youtube_import_enabled": any(p["id"] == "youtube" for p in platforms),
        "supported_extensions": list(SUPPORTED_EXTENSIONS),
        "max_upload_bytes": settings.media_max_bytes,
    }
