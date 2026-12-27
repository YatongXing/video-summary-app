"""Centralized 12-factor environment configuration."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import os
from pathlib import Path
from urllib.parse import urlparse


def _bool_env(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    raw = os.getenv(name)
    value = default if raw is None or not raw.strip() else int(raw.strip())
    if minimum is not None and value < minimum:
        return minimum
    if maximum is not None and value > maximum:
        return maximum
    return value


def _float_env(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = os.getenv(name)
    value = default if raw is None or not raw.strip() else float(raw.strip())
    if minimum is not None and value < minimum:
        return minimum
    return value


def _csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    items = tuple(item.strip() for item in raw.split(",") if item.strip())
    return items or default


@dataclass(frozen=True)
class Settings:
    # Database
    database_url: str
    db_pool_min_size: int
    db_pool_max_size: int
    task_db_timeout_seconds: int

    # Object storage (universal S3-compatible)
    s3_endpoint_url: str
    s3_bucket: str
    s3_access_key: str
    s3_secret_key: str
    s3_region: str
    s3_addressing_style: str

    # Auth & security
    auth_cookie_secure: bool
    auth_session_seconds: int
    auth_allowed_origins: tuple[str, ...]
    auth_window_seconds: int
    auth_block_seconds: int
    auth_account_limit: int
    auth_source_limit: int
    auth_register_source_limit: int
    admin_search_actor_limit: int
    admin_search_source_limit: int

    # Quota
    user_credit_limit: int
    user_credit_recovery_seconds: int

    # Queue & worker
    queue_global_concurrency: int
    worker_concurrency: int
    worker_lease_seconds: int
    worker_heartbeat_seconds: int
    worker_poll_seconds: float
    worker_shutdown_seconds: float
    cleanup_enabled: bool
    cleanup_poll_seconds: float
    task_retention_days: int
    task_max_retries: int
    visual_batch_concurrency: int
    visual_sample_interval_seconds: float
    visual_max_samples: int
    visual_max_batches: int

    # Media limits & binaries
    media_max_bytes: int
    media_max_duration_seconds: int
    media_probe_timeout_seconds: int
    import_upload_timeout_seconds: int
    preprocess_timeout_seconds: float
    ffmpeg_bin: str
    ffprobe_bin: str
    work_dir: Path

    # Sources & public config
    url_import_enabled: bool
    bilibili_import_enabled: bool
    youtube_import_enabled: bool
    youtube_proxy: str
    youtube_cookies_file: str
    youtube_pot_server_url: str
    support_email: str

    # Models & ASR
    summary_timeout_seconds: int
    model_secret_encryption_key: str
    allow_private_model_urls: bool

    # SaaS: Turnstile, email verification, hybrid credits & presigned uploads
    turnstile_enabled: bool
    turnstile_secret_key: str
    turnstile_site_key: str
    email_provider: str
    resend_api_key: str
    email_from: str
    allow_log_email_in_prod: bool
    email_verification_required: bool
    trial_credits_on_verify: int
    trial_max_duration_seconds: int
    trial_max_upload_bytes: int
    presigned_upload_enabled: bool
    legacy_direct_upload_enabled: bool
    s3_public_endpoint_url: str
    s3_presign_expires_seconds: int
    worker_idle_poll_seconds: float
    media_retention_hours: int
    origin_proxy_secret: str
    allow_direct_origin_in_prod: bool


def load_settings() -> Settings:
    default_origins = (
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:8000",
        "http://localhost:8000",
        "http://127.0.0.1:8080",
        "http://localhost:8080",
    )
    addressing = os.getenv("S3_ADDRESSING_STYLE", "path").strip().lower()
    if addressing not in ("path", "virtual", "auto"):
        addressing = "path"
    return Settings(
        database_url=os.getenv("DATABASE_URL", "").strip(),
        db_pool_min_size=_int_env("DB_POOL_MIN_SIZE", 1, minimum=1, maximum=50),
        db_pool_max_size=_int_env("DB_POOL_MAX_SIZE", 10, minimum=1, maximum=100),
        task_db_timeout_seconds=_int_env("TASK_DB_TIMEOUT_SECONDS", 5, minimum=1, maximum=60),
        s3_endpoint_url=os.getenv("S3_ENDPOINT_URL", "").strip(),
        s3_bucket=os.getenv("S3_BUCKET", "video-summary-private").strip() or "video-summary-private",
        s3_access_key=os.getenv("S3_ACCESS_KEY", "").strip(),
        s3_secret_key=os.getenv("S3_SECRET_KEY", "").strip(),
        s3_region=os.getenv("S3_REGION", "us-east-1").strip() or "us-east-1",
        s3_addressing_style=addressing,
        auth_cookie_secure=_bool_env("AUTH_COOKIE_SECURE", False),
        auth_session_seconds=_int_env("AUTH_SESSION_SECONDS", 28800, minimum=60),
        auth_allowed_origins=_csv_env("AUTH_ALLOWED_ORIGINS", default_origins),
        auth_window_seconds=_int_env("AUTH_WINDOW_SECONDS", 900, minimum=1),
        auth_block_seconds=_int_env("AUTH_BLOCK_SECONDS", 900, minimum=1),
        auth_account_limit=_int_env("AUTH_ACCOUNT_LIMIT", 5, minimum=1),
        auth_source_limit=_int_env("AUTH_SOURCE_LIMIT", 20, minimum=1),
        auth_register_source_limit=_int_env("AUTH_REGISTER_SOURCE_LIMIT", 20, minimum=1),
        admin_search_actor_limit=_int_env("ADMIN_SEARCH_ACTOR_LIMIT", 60, minimum=1),
        admin_search_source_limit=_int_env("ADMIN_SEARCH_SOURCE_LIMIT", 300, minimum=1),
        user_credit_limit=_int_env("USER_CREDIT_LIMIT", 1, minimum=1, maximum=1000),
        user_credit_recovery_seconds=_int_env("USER_CREDIT_RECOVERY_SECONDS", 21600, minimum=60),
        queue_global_concurrency=_int_env("QUEUE_GLOBAL_CONCURRENCY", 4, minimum=1, maximum=100),
        worker_concurrency=_int_env("WORKER_CONCURRENCY", 2, minimum=1, maximum=32),
        worker_lease_seconds=_int_env("WORKER_LEASE_SECONDS", 60, minimum=10, maximum=3600),
        worker_heartbeat_seconds=_int_env("WORKER_HEARTBEAT_SECONDS", 10, minimum=1, maximum=600),
        worker_poll_seconds=_float_env("WORKER_POLL_SECONDS", 1.0, minimum=0.1),
        worker_shutdown_seconds=_float_env("WORKER_SHUTDOWN_SECONDS", 10.0, minimum=1.0),
        cleanup_enabled=_bool_env("CLEANUP_ENABLED", True),
        cleanup_poll_seconds=_float_env("CLEANUP_POLL_SECONDS", 30.0, minimum=1.0),
        task_retention_days=_int_env("TASK_RETENTION_DAYS", 30, minimum=1),
        task_max_retries=_int_env("TASK_MAX_RETRIES", 20, minimum=1, maximum=100),
        visual_batch_concurrency=_int_env("VISUAL_BATCH_CONCURRENCY", 3, minimum=1, maximum=16),
        visual_sample_interval_seconds=_float_env("VISUAL_SAMPLE_INTERVAL_SECONDS", 6.0, minimum=1.0),
        visual_max_samples=_int_env("VISUAL_MAX_SAMPLES", 240, minimum=4, maximum=1000),
        visual_max_batches=_int_env("VISUAL_MAX_BATCHES", 20, minimum=1, maximum=50),
        media_max_bytes=_int_env("MEDIA_MAX_BYTES", 2_000_000_000, minimum=1024),
        media_max_duration_seconds=_int_env("MEDIA_MAX_DURATION_SECONDS", 7200, minimum=1),
        media_probe_timeout_seconds=_int_env("MEDIA_PROBE_TIMEOUT_SECONDS", 30, minimum=1, maximum=120),
        import_upload_timeout_seconds=_int_env("IMPORT_UPLOAD_TIMEOUT_SECONDS", 1800, minimum=1, maximum=3600),
        preprocess_timeout_seconds=_float_env("PREPROCESS_TIMEOUT_SECONDS", 1800.0, minimum=1.0),
        ffmpeg_bin=os.getenv("FFMPEG_BIN", "ffmpeg").strip() or "ffmpeg",
        ffprobe_bin=os.getenv("FFPROBE_BIN", "ffprobe").strip() or "ffprobe",
        work_dir=Path(os.getenv("WORK_DIR", "/tmp/vsa-work")),
        url_import_enabled=_bool_env("URL_IMPORT_ENABLED", True),
        bilibili_import_enabled=_bool_env("BILIBILI_IMPORT_ENABLED", True),
        youtube_import_enabled=_bool_env("YOUTUBE_IMPORT_ENABLED", True),
        youtube_proxy=os.getenv("YOUTUBE_PROXY", "").strip(),
        youtube_cookies_file=os.getenv("YOUTUBE_COOKIES_FILE", "").strip(),
        youtube_pot_server_url=os.getenv("YOUTUBE_POT_SERVER_URL", "").strip(),
        support_email=os.getenv("SUPPORT_EMAIL", "").strip(),
        summary_timeout_seconds=_int_env("SUMMARY_TIMEOUT_SECONDS", 3600, minimum=1, maximum=3600),
        model_secret_encryption_key=os.getenv("MODEL_SECRET_ENCRYPTION_KEY", "").strip(),
        allow_private_model_urls=_bool_env("ALLOW_PRIVATE_MODEL_URLS", False),
        turnstile_enabled=_bool_env("TURNSTILE_ENABLED", False),
        turnstile_secret_key=os.getenv("TURNSTILE_SECRET_KEY", "").strip(),
        turnstile_site_key=os.getenv("TURNSTILE_SITE_KEY", "").strip(),
        email_provider=(os.getenv("EMAIL_PROVIDER", "log").strip().lower() or "log"),
        resend_api_key=os.getenv("RESEND_API_KEY", "").strip(),
        email_from=os.getenv("EMAIL_FROM", "").strip(),
        allow_log_email_in_prod=_bool_env("ALLOW_LOG_EMAIL_IN_PROD", False),
        email_verification_required=_bool_env("EMAIL_VERIFICATION_REQUIRED", True),
        trial_credits_on_verify=_int_env("TRIAL_CREDITS_ON_VERIFY", 1, minimum=0),
        trial_max_duration_seconds=_int_env("TRIAL_MAX_DURATION_SECONDS", 900, minimum=60),
        trial_max_upload_bytes=_int_env("TRIAL_MAX_UPLOAD_BYTES", 200_000_000, minimum=1024),
        presigned_upload_enabled=_bool_env("PRESIGNED_UPLOAD_ENABLED", True),
        legacy_direct_upload_enabled=_bool_env("LEGACY_DIRECT_UPLOAD_ENABLED", True),
        s3_public_endpoint_url=os.getenv("S3_PUBLIC_ENDPOINT_URL", "").strip(),
        s3_presign_expires_seconds=_int_env("S3_PRESIGN_EXPIRES_SECONDS", 900, minimum=60),
        worker_idle_poll_seconds=_float_env("WORKER_IDLE_POLL_SECONDS", 2.5, minimum=0.5),
        media_retention_hours=_int_env("MEDIA_RETENTION_HOURS", 24, minimum=1),
        origin_proxy_secret=os.getenv("ORIGIN_PROXY_SECRET", "").strip(),
        allow_direct_origin_in_prod=_bool_env("ALLOW_DIRECT_ORIGIN_IN_PROD", False),
    )


def validate_settings(settings: Settings | None = None) -> None:
    """Fail-closed startup validation for SaaS security and upload settings."""
    cfg = get_settings() if settings is None else settings
    if cfg.turnstile_enabled and (not cfg.turnstile_secret_key or not cfg.turnstile_site_key):
        raise ValueError("TURNSTILE_SECRET_KEY and TURNSTILE_SITE_KEY are required when TURNSTILE_ENABLED is true")
    if cfg.email_provider not in ("log", "resend"):
        raise ValueError("EMAIL_PROVIDER must be 'log' or 'resend'")
    if cfg.email_provider == "resend" and (not cfg.resend_api_key or not cfg.email_from):
        raise ValueError("RESEND_API_KEY and EMAIL_FROM are required when EMAIL_PROVIDER is 'resend'")
    if (
        cfg.auth_cookie_secure
        and cfg.email_verification_required
        and cfg.email_provider == "log"
        and not cfg.allow_log_email_in_prod
    ):
        raise ValueError(
            "EMAIL_PROVIDER='log' is not allowed when AUTH_COOKIE_SECURE and EMAIL_VERIFICATION_REQUIRED "
            "are true unless ALLOW_LOG_EMAIL_IN_PROD=true"
        )
    if not cfg.presigned_upload_enabled and not cfg.legacy_direct_upload_enabled:
        raise ValueError("At least one of PRESIGNED_UPLOAD_ENABLED or LEGACY_DIRECT_UPLOAD_ENABLED must be true")
    if cfg.s3_public_endpoint_url:
        parsed_s3 = urlparse(cfg.s3_public_endpoint_url)
        if parsed_s3.scheme not in ("http", "https") or not parsed_s3.netloc:
            raise ValueError("S3_PUBLIC_ENDPOINT_URL must be a valid http:// or https:// URL")
    if cfg.auth_cookie_secure and not cfg.model_secret_encryption_key:
        raise ValueError("MODEL_SECRET_ENCRYPTION_KEY is required when AUTH_COOKIE_SECURE=true")
    if cfg.auth_cookie_secure and not cfg.origin_proxy_secret and not cfg.allow_direct_origin_in_prod:
        raise RuntimeError(
            "ORIGIN_PROXY_SECRET is required when AUTH_COOKIE_SECURE=true (or set ALLOW_DIRECT_ORIGIN_IN_PROD=true)"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
