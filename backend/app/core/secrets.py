"""Fernet symmetric encryption and masking for stored API keys."""

from __future__ import annotations

from base64 import urlsafe_b64encode
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

_VERSION_PREFIX = "fernet:"
_DEV_FALLBACK_SEED = "vsa-local-dev-model-secret-fallback-key"
_warned_dev_fallback = False


def _fernet() -> Fernet:
    global _warned_dev_fallback
    settings = get_settings()
    raw = settings.model_secret_encryption_key.strip()
    if raw:
        digest = hashlib.sha256(f"vsa-model-secret-master:{raw}".encode("utf-8")).digest()
    else:
        if settings.auth_cookie_secure:
            raise AppError(
                "ENCRYPTION_KEY_MISSING",
                "服务端未配置 MODEL_SECRET_ENCRYPTION_KEY，无法保存自定义 API Key。",
                status=503,
            )
        if not _warned_dev_fallback:
            _warned_dev_fallback = True
            logger.warning(
                "MODEL_SECRET_ENCRYPTION_KEY is not set; using deterministic local development key derivation."
            )
        seed = settings.database_url.strip() or _DEV_FALLBACK_SEED
        digest = hashlib.sha256(f"vsa-model-secret-dev:{seed}".encode("utf-8")).digest()
    return Fernet(urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using cryptography.fernet.Fernet."""
    if not isinstance(plaintext, str):
        raise ValueError("Secret must be a string")
    token = _fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return _VERSION_PREFIX + token


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt and verify a Fernet-encrypted secret produced by encrypt_secret."""
    if not isinstance(ciphertext, str) or not ciphertext.startswith(_VERSION_PREFIX):
        raise ValueError("Unsupported encrypted secret format")
    token = ciphertext[len(_VERSION_PREFIX):].encode("ascii")
    try:
        return _fernet().decrypt(token).decode("utf-8")
    except (InvalidToken, ValueError):
        raise ValueError("Encrypted secret integrity check failed") from None


def mask_api_key(plaintext: str) -> str:
    """Return a non-sensitive display hint for an API key."""
    cleaned = plaintext.strip() if isinstance(plaintext, str) else ""
    if not cleaned:
        return ""
    if len(cleaned) <= 4:
        return "****"
    if len(cleaned) <= 8:
        return "****" + cleaned[-2:]
    if cleaned.startswith("sk-"):
        return "sk-****" + cleaned[-4:]
    return cleaned[:3] + "****" + cleaned[-4:]
