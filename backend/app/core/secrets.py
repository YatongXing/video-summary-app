"""Versioned symmetric encryption and masking for stored API keys (stdlib-only)."""

from __future__ import annotations

from base64 import urlsafe_b64decode, urlsafe_b64encode
import hashlib
import hmac
import logging
import secrets

from app.core.config import get_settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

_VERSION_PREFIX = "v1:"
_NONCE_LEN = 16
_MAC_LEN = 32
_DEV_FALLBACK_SEED = "vsa-local-dev-model-secret-fallback-key"
_warned_dev_fallback = False


def _master_key_bytes() -> bytes:
    global _warned_dev_fallback
    settings = get_settings()
    raw = settings.model_secret_encryption_key.strip()
    if raw:
        return hashlib.sha256(f"vsa-model-secret-master:{raw}".encode("utf-8")).digest()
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
    return hashlib.sha256(f"vsa-model-secret-dev:{seed}".encode("utf-8")).digest()


def _derive_subkeys(master: bytes) -> tuple[bytes, bytes]:
    enc_key = hmac.new(master, b"enc", hashlib.sha256).digest()
    mac_key = hmac.new(master, b"mac", hashlib.sha256).digest()
    return enc_key, mac_key


def _xor_keystream(data: bytes, enc_key: bytes, nonce: bytes) -> bytes:
    if not data:
        return b""
    out = bytearray(len(data))
    counter = 0
    offset = 0
    while offset < len(data):
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(8, "big")).digest()
        chunk_len = min(len(block), len(data) - offset)
        for i in range(chunk_len):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += chunk_len
        counter += 1
    return bytes(out)


def encrypt_secret(plaintext: str) -> str:
    """Encrypt a secret string using SHA-256 CTR + HMAC-SHA256 (encrypt-then-MAC)."""
    if not isinstance(plaintext, str):
        raise ValueError("Secret must be a string")
    raw = plaintext.encode("utf-8")
    enc_key, mac_key = _derive_subkeys(_master_key_bytes())
    nonce = secrets.token_bytes(_NONCE_LEN)
    ciphertext = _xor_keystream(raw, enc_key, nonce)
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    token = urlsafe_b64encode(nonce + ciphertext + tag).decode("ascii")
    return _VERSION_PREFIX + token


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt and verify an encrypted secret produced by encrypt_secret."""
    if not isinstance(ciphertext, str) or not ciphertext.startswith(_VERSION_PREFIX):
        raise ValueError("Unsupported encrypted secret format")
    encoded = ciphertext[len(_VERSION_PREFIX):]
    try:
        blob = urlsafe_b64decode(encoded.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise ValueError("Corrupted encrypted secret") from None
    if len(blob) < _NONCE_LEN + _MAC_LEN:
        raise ValueError("Corrupted encrypted secret")
    nonce = blob[:_NONCE_LEN]
    tag = blob[-_MAC_LEN:]
    body = blob[_NONCE_LEN:-_MAC_LEN]
    enc_key, mac_key = _derive_subkeys(_master_key_bytes())
    expected = hmac.new(mac_key, b"v1" + nonce + body, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError("Encrypted secret integrity check failed")
    plaintext = _xor_keystream(body, enc_key, nonce)
    return plaintext.decode("utf-8")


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
