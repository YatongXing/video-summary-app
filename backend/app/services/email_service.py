"""Email sender adapters (Resend HTTPS API + safe log sender for dev/tests)."""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)

RESEND_EMAILS_URL = "https://api.resend.com/emails"
RESEND_TIMEOUT_SECONDS = 10.0


class EmailSender(Protocol):
    def send_verification_code(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        language: str = "zh",
    ) -> None: ...


def _render_verification_email(code: str, purpose: str, language: str) -> tuple[str, str]:
    lang = "en" if (language or "").strip().lower() == "en" else "zh"
    if purpose == "PASSWORD_RESET":
        if lang == "en":
            return (
                "Video Summary App — Password Reset Code",
                f"Your password reset code is: {code}\n\n"
                "This code expires in 15 minutes. If you did not request a password reset, please ignore this email.",
            )
        return (
            "Video Summary App — 密码重置验证码",
            f"您的密码重置验证码为：{code}\n\n"
            "该验证码将在 15 分钟后过期。如果不是您本人操作，请忽略此邮件。",
        )

    if lang == "en":
        return (
            "Video Summary App — Email Verification Code",
            f"Your email verification code is: {code}\n\n"
            "This code expires in 15 minutes. If you did not create an account, please ignore this email.",
        )
    return (
        "Video Summary App — 邮箱验证码",
        f"您的邮箱验证码为：{code}\n\n"
        "该验证码将在 15 分钟后过期。如果不是您本人操作，请忽略此邮件。",
    )


class LogEmailSender:
    """Development/test sender that logs verification codes without external calls."""

    def send_verification_code(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        language: str = "zh",
    ) -> None:
        logger.info("[EMAIL_LOG] purpose=%s to=%s code=%s", purpose, to_email, code)


class ResendEmailSender:
    """Production email sender using Resend HTTPS API."""

    def __init__(self, *, api_key: str, email_from: str, timeout: float = RESEND_TIMEOUT_SECONDS):
        self._api_key = api_key
        self._email_from = email_from
        self._timeout = timeout

    def send_verification_code(
        self,
        *,
        to_email: str,
        code: str,
        purpose: str,
        language: str = "zh",
    ) -> None:
        subject, text_body = _render_verification_email(code, purpose, language)
        try:
            response = httpx.post(
                RESEND_EMAILS_URL,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": self._email_from,
                    "to": [to_email],
                    "subject": subject,
                    "text": text_body,
                },
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            logger.warning("Resend email delivery failed: %s", type(exc).__name__)
            raise RuntimeError("Email delivery failed") from None

        if response.status_code >= 400:
            logger.warning("Resend email delivery rejected with HTTP %d", response.status_code)
            raise RuntimeError(f"Email delivery failed (HTTP {response.status_code})")


def get_email_sender() -> EmailSender:
    settings = get_settings()
    if settings.email_provider == "resend":
        if not settings.resend_api_key or not settings.email_from:
            raise ValueError("RESEND_API_KEY and EMAIL_FROM are required when EMAIL_PROVIDER is 'resend'")
        return ResendEmailSender(
            api_key=settings.resend_api_key,
            email_from=settings.email_from,
        )
    if settings.email_provider == "log":
        return LogEmailSender()
    raise ValueError("EMAIL_PROVIDER must be 'log' or 'resend'")
