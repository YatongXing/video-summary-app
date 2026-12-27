"""Cloudflare Turnstile human-verification adapter (fail-closed when enabled)."""

from __future__ import annotations

import logging

import httpx

from app.core.config import get_settings
from app.core.errors import AuthError

logger = logging.getLogger(__name__)

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
TURNSTILE_TIMEOUT_SECONDS = 8.0
MAX_TOKEN_LENGTH = 4096


def verify_turnstile(token: str | None, *, remote_ip: str | None = None) -> None:
    """Verify a Turnstile response token. No-op when TURNSTILE_ENABLED is false."""
    settings = get_settings()
    if not settings.turnstile_enabled:
        return
    if not isinstance(token, str):
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400)
    cleaned = token.strip()
    if not cleaned or len(cleaned) > MAX_TOKEN_LENGTH:
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400)
    if not settings.turnstile_secret_key:
        logger.warning("Turnstile enabled without secret key configured")
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400)

    payload: dict[str, str] = {
        "secret": settings.turnstile_secret_key,
        "response": cleaned,
    }
    if remote_ip:
        payload["remoteip"] = remote_ip

    try:
        response = httpx.post(
            TURNSTILE_VERIFY_URL,
            data=payload,
            timeout=TURNSTILE_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        logger.warning("Turnstile verification request failed: %s", type(exc).__name__)
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400) from None

    if response.status_code != 200:
        logger.warning("Turnstile verification returned HTTP %d", response.status_code)
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400)

    try:
        body = response.json()
    except ValueError:
        logger.warning("Turnstile verification returned invalid JSON")
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400) from None

    if not isinstance(body, dict) or body.get("success") is not True:
        raise AuthError("TURNSTILE_FAILED", "Human verification failed", status=400)
