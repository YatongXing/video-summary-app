"""Unit tests for centralized settings, error hierarchy, security helpers, and admin CLI."""

from contextlib import contextmanager

import pytest

from app import cli
from app.core import config, errors, security


def test_settings_defaults_and_override(monkeypatch):
    config.reset_settings_cache()
    monkeypatch.setenv("WORKER_CONCURRENCY", "5")
    monkeypatch.setenv("QUEUE_GLOBAL_CONCURRENCY", "12")
    monkeypatch.setenv("VISUAL_BATCH_CONCURRENCY", "4")
    monkeypatch.setenv("VISUAL_MAX_SAMPLES", "120")
    monkeypatch.setenv("VISUAL_MAX_BATCHES", "10")
    monkeypatch.setenv("TASK_MAX_RETRIES", "15")
    monkeypatch.setenv("USER_CREDIT_LIMIT", "3")
    monkeypatch.setenv("S3_REGION", "ap-southeast-1")
    monkeypatch.setenv("S3_ADDRESSING_STYLE", "virtual")
    settings = config.get_settings()
    assert settings.worker_concurrency == 5
    assert settings.queue_global_concurrency == 12
    assert settings.visual_batch_concurrency == 4
    assert settings.visual_max_samples == 120
    assert settings.visual_max_batches == 10
    assert settings.task_max_retries == 15
    assert settings.user_credit_limit == 3
    assert settings.s3_region == "ap-southeast-1"
    assert settings.s3_addressing_style == "virtual"
    for removed in (
        "dashscope_api_key",
        "dashscope_base_url",
        "worker_processor_mode",
        "model_calls_enabled_raw",
        "max_signed_in_accounts",
        "audit_deletion_retention_days",
    ):
        assert not hasattr(settings, removed)
    config.reset_settings_cache()


def test_saas_settings_defaults_and_overrides(monkeypatch):
    for var in (
        "TURNSTILE_ENABLED",
        "TURNSTILE_SECRET_KEY",
        "TURNSTILE_SITE_KEY",
        "EMAIL_PROVIDER",
        "RESEND_API_KEY",
        "EMAIL_FROM",
        "ALLOW_LOG_EMAIL_IN_PROD",
        "EMAIL_VERIFICATION_REQUIRED",
        "TRIAL_CREDITS_ON_VERIFY",
        "TRIAL_MAX_DURATION_SECONDS",
        "PRESIGNED_UPLOAD_ENABLED",
        "LEGACY_DIRECT_UPLOAD_ENABLED",
        "S3_PUBLIC_ENDPOINT_URL",
        "S3_PRESIGN_EXPIRES_SECONDS",
        "WORKER_IDLE_POLL_SECONDS",
        "MEDIA_RETENTION_HOURS",
        "AUTH_COOKIE_SECURE",
        "ORIGIN_PROXY_SECRET",
        "ALLOW_DIRECT_ORIGIN_IN_PROD",
    ):
        monkeypatch.delenv(var, raising=False)
    config.reset_settings_cache()
    defaults = config.get_settings()
    assert defaults.turnstile_enabled is False
    assert defaults.turnstile_secret_key == ""
    assert defaults.turnstile_site_key == ""
    assert defaults.email_provider == "log"
    assert defaults.resend_api_key == ""
    assert defaults.email_from == ""
    assert defaults.allow_log_email_in_prod is False
    assert defaults.email_verification_required is True
    assert defaults.trial_credits_on_verify == 1
    assert defaults.trial_max_duration_seconds == 900
    assert defaults.presigned_upload_enabled is True
    assert defaults.legacy_direct_upload_enabled is True
    assert defaults.s3_public_endpoint_url == ""
    assert defaults.s3_presign_expires_seconds == 900
    assert defaults.worker_idle_poll_seconds == 2.5
    assert defaults.media_retention_hours == 24
    config.validate_settings(defaults)

    monkeypatch.setenv("TURNSTILE_ENABLED", "true")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "ts-secret")
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "ts-site")
    monkeypatch.setenv("EMAIL_PROVIDER", "RESEND")
    monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
    monkeypatch.setenv("EMAIL_FROM", "noreply@example.com")
    monkeypatch.setenv("TRIAL_CREDITS_ON_VERIFY", "0")
    monkeypatch.setenv("TRIAL_MAX_DURATION_SECONDS", "15")  # clamped to min 60
    monkeypatch.setenv("S3_PUBLIC_ENDPOINT_URL", "https://r2.example.com")
    monkeypatch.setenv("S3_PRESIGN_EXPIRES_SECONDS", "30")  # clamped to min 60
    monkeypatch.setenv("WORKER_IDLE_POLL_SECONDS", "0.1")  # clamped to min 0.5
    monkeypatch.setenv("MEDIA_RETENTION_HOURS", "0")  # clamped to min 1
    config.reset_settings_cache()
    overridden = config.get_settings()
    assert overridden.turnstile_enabled is True
    assert overridden.turnstile_secret_key == "ts-secret"
    assert overridden.turnstile_site_key == "ts-site"
    assert overridden.email_provider == "resend"
    assert overridden.resend_api_key == "re_test_key"
    assert overridden.email_from == "noreply@example.com"
    assert overridden.trial_credits_on_verify == 0
    assert overridden.trial_max_duration_seconds == 60
    assert overridden.s3_public_endpoint_url == "https://r2.example.com"
    assert overridden.s3_presign_expires_seconds == 60
    assert overridden.worker_idle_poll_seconds == 0.5
    assert overridden.media_retention_hours == 1
    config.validate_settings(overridden)
    config.reset_settings_cache()


def _make_settings(monkeypatch, **overrides):
    for var in (
        "TURNSTILE_ENABLED",
        "TURNSTILE_SECRET_KEY",
        "EMAIL_PROVIDER",
        "RESEND_API_KEY",
        "EMAIL_FROM",
        "ALLOW_LOG_EMAIL_IN_PROD",
        "EMAIL_VERIFICATION_REQUIRED",
        "AUTH_COOKIE_SECURE",
        "PRESIGNED_UPLOAD_ENABLED",
        "LEGACY_DIRECT_UPLOAD_ENABLED",
        "S3_PUBLIC_ENDPOINT_URL",
        "MODEL_SECRET_ENCRYPTION_KEY",
        "ORIGIN_PROXY_SECRET",
        "ALLOW_DIRECT_ORIGIN_IN_PROD",
    ):
        monkeypatch.delenv(var, raising=False)
    for k, v in overrides.items():
        monkeypatch.setenv(k, v)
    config.reset_settings_cache()
    return config.get_settings()


@pytest.mark.parametrize(
    ("env", "match"),
    [
        ({"TURNSTILE_ENABLED": "true"}, "TURNSTILE_SECRET_KEY"),
        ({"TURNSTILE_ENABLED": "true", "TURNSTILE_SECRET_KEY": "ts-sec"}, "TURNSTILE_SITE_KEY"),
        ({"EMAIL_PROVIDER": "smtp"}, "EMAIL_PROVIDER"),
        ({"EMAIL_PROVIDER": "resend", "EMAIL_FROM": "a@example.com"}, "RESEND_API_KEY"),
        ({"EMAIL_PROVIDER": "resend", "RESEND_API_KEY": "re_secret_value"}, "EMAIL_FROM"),
        ({"AUTH_COOKIE_SECURE": "true", "EMAIL_VERIFICATION_REQUIRED": "true", "EMAIL_PROVIDER": "log"}, "ALLOW_LOG_EMAIL_IN_PROD"),
        ({"PRESIGNED_UPLOAD_ENABLED": "false", "LEGACY_DIRECT_UPLOAD_ENABLED": "false"}, "PRESIGNED_UPLOAD_ENABLED"),
        ({"S3_PUBLIC_ENDPOINT_URL": "ftp://r2.example.com"}, "S3_PUBLIC_ENDPOINT_URL"),
        ({"S3_PUBLIC_ENDPOINT_URL": "r2.example.com"}, "S3_PUBLIC_ENDPOINT_URL"),
    ],
)
def test_validate_settings_fail_closed(monkeypatch, env, match):
    settings = _make_settings(monkeypatch, **env)
    with pytest.raises(ValueError, match=match) as exc_info:
        config.validate_settings(settings)
    assert "re_secret_value" not in str(exc_info.value)
    config.reset_settings_cache()


@pytest.mark.parametrize(
    "env",
    [
        {"AUTH_COOKIE_SECURE": "true", "EMAIL_VERIFICATION_REQUIRED": "true", "EMAIL_PROVIDER": "log", "ALLOW_LOG_EMAIL_IN_PROD": "true", "MODEL_SECRET_ENCRYPTION_KEY": "fernet-dummy", "ORIGIN_PROXY_SECRET": "ops-sec"},
        {"AUTH_COOKIE_SECURE": "true", "EMAIL_VERIFICATION_REQUIRED": "false", "EMAIL_PROVIDER": "log", "MODEL_SECRET_ENCRYPTION_KEY": "fernet-dummy", "ALLOW_DIRECT_ORIGIN_IN_PROD": "true"},
        {"AUTH_COOKIE_SECURE": "true", "EMAIL_VERIFICATION_REQUIRED": "true", "EMAIL_PROVIDER": "resend", "RESEND_API_KEY": "re_k", "EMAIL_FROM": "noreply@example.com", "MODEL_SECRET_ENCRYPTION_KEY": "fernet-dummy", "ORIGIN_PROXY_SECRET": "ops-sec"},
        {"PRESIGNED_UPLOAD_ENABLED": "true", "LEGACY_DIRECT_UPLOAD_ENABLED": "false"},
        {"PRESIGNED_UPLOAD_ENABLED": "false", "LEGACY_DIRECT_UPLOAD_ENABLED": "true"},
        {"S3_PUBLIC_ENDPOINT_URL": "http://127.0.0.1:9000"},
    ],
)
def test_validate_settings_valid_combinations(monkeypatch, env):
    settings = _make_settings(monkeypatch, **env)
    config.validate_settings(settings)
    config.reset_settings_cache()


def test_validate_settings_requires_origin_proxy_secret_and_encryption_key_in_prod(monkeypatch):
    no_key = _make_settings(
        monkeypatch,
        AUTH_COOKIE_SECURE="true",
        EMAIL_VERIFICATION_REQUIRED="false",
        ORIGIN_PROXY_SECRET="ops-sec",
    )
    with pytest.raises(ValueError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        config.validate_settings(no_key)

    settings = _make_settings(
        monkeypatch,
        AUTH_COOKIE_SECURE="true",
        EMAIL_VERIFICATION_REQUIRED="false",
        MODEL_SECRET_ENCRYPTION_KEY="fernet-dummy",
    )
    with pytest.raises(RuntimeError, match="ORIGIN_PROXY_SECRET"):
        config.validate_settings(settings)
    config.reset_settings_cache()


def test_error_hierarchy_statuses():
    assert errors.InputError().status == 422
    assert errors.AuthError().status == 401
    assert errors.NotFoundError().status == 404
    assert errors.ConflictError().status == 409
    rl = errors.RateLimitError(retry_after=15)
    assert rl.status == 429
    assert rl.headers == {"Retry-After": "15"}


def test_password_hash_and_verify():
    hashed = security.password_hash("StrongPass!123")
    assert hashed.startswith("scrypt$32768$8$3$")
    assert security.verify_password("StrongPass!123", hashed) is True
    assert security.verify_password("wrong-password", hashed) is False


def test_normalizers():
    assert security.normalize_email("  Alice@Example.COM ") == "alice@example.com"
    assert security.normalize_username("  ", fallback_email="alice@example.com") == "alice"
    assert security.normalize_theme("GRAY") == "gray"
    assert security.normalize_language("EN") == "en"
    assert not hasattr(security, "accounts_csrf_token")


def test_client_ip_trusts_proxy_headers_only_with_valid_secret(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("ORIGIN_PROXY_SECRET", "edge-secret-123")
    config.reset_settings_cache()
    try:
        peer = SimpleNamespace(host="172.18.0.1")
        # Missing/wrong secret ignores spoofed headers
        req_untrusted = SimpleNamespace(client=peer, headers={"cf-connecting-ip": "203.0.113.9"})
        assert security.client_ip(req_untrusted) == "172.18.0.1"
        req_wrong = SimpleNamespace(
            client=peer,
            headers={"x-origin-proxy-secret": "bad", "cf-connecting-ip": "203.0.113.9"},
        )
        assert security.client_ip(req_wrong) == "172.18.0.1"
        # Valid secret accepts CF-Connecting-IP
        req_ok = SimpleNamespace(
            client=peer,
            headers={"x-origin-proxy-secret": "edge-secret-123", "cf-connecting-ip": "203.0.113.9"},
        )
        assert security.client_ip(req_ok) == "203.0.113.9"
        # Double-hop: outer X-Real-IP written by Pages Function wins over second-hop CF-Connecting-IP
        req_double_hop = SimpleNamespace(
            client=peer,
            headers={
                "x-origin-proxy-secret": "edge-secret-123",
                "cf-connecting-ip": "2a06:98c0::103",
                "x-real-ip": "203.0.113.9",
            },
        )
        assert security.client_ip(req_double_hop) == "203.0.113.9"
        # Invalid X-Real-IP falls back to X-Forwarded-For / CF-Connecting-IP
        req_fallback = SimpleNamespace(
            client=peer,
            headers={
                "x-origin-proxy-secret": "edge-secret-123",
                "x-real-ip": "not-an-ip",
                "x-forwarded-for": "198.51.100.7, 10.0.0.1",
                "cf-connecting-ip": "2a06:98c0::103",
            },
        )
        assert security.client_ip(req_fallback) == "198.51.100.7"
    finally:
        config.reset_settings_cache()


def test_cli_promote_demote_protects_last_admin(monkeypatch, capsys):
    users = {
        "alice@example.com": {"id": "u1", "email_normalized": "alice@example.com", "username": "alice", "role": "USER", "disabled_at": None},
        "bob@example.com": {"id": "u2", "email_normalized": "bob@example.com", "username": "bob", "role": "USER", "disabled_at": None},
    }

    class _Cur:
        def __init__(self, row=None, rows=None):
            self._row = row
            self._rows = rows if rows is not None else ([] if row is None else [row])

        def fetchone(self):
            return self._row

        def fetchall(self):
            return list(self._rows)

    class _Conn:
        def execute(self, sql, params=()):
            s = " ".join(sql.split())
            if "pg_advisory_xact_lock" in s:
                assert params == (cli.account_service.ADMIN_MUTATION_LOCK_ID,)
                return _Cur()
            if "SET role = 'ADMIN'" in s:
                row = users.get(params[0])
                if row and row["disabled_at"] is None:
                    row["role"] = "ADMIN"
                    return _Cur(row=dict(row))
                return _Cur(row=None)
            if "SELECT id, email_normalized FROM users WHERE role = 'ADMIN'" in s:
                assert "ORDER BY id FOR UPDATE" in s
                return _Cur(rows=sorted([dict(r) for r in users.values() if r["role"] == "ADMIN" and r["disabled_at"] is None], key=lambda x: x["id"]))
            if "SET role = 'USER'" in s:
                for r in users.values():
                    if r["id"] == params[0]:
                        r["role"] = "USER"
                return _Cur()
            if "SELECT id, email_normalized, username, created_at FROM users" in s:
                return _Cur(rows=[dict(r) for r in users.values() if r["role"] == "ADMIN" and r["disabled_at"] is None])
            raise AssertionError(f"Unexpected SQL: {s}")

    @contextmanager
    def fake_connect(bounded=True):
        yield _Conn()

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    config.reset_settings_cache()
    monkeypatch.setattr(cli.database, "connect", fake_connect)
    monkeypatch.setattr(cli.database, "close_pool", lambda: None)

    assert cli.main(["promote-admin", "alice@example.com"]) == 0
    assert users["alice@example.com"]["role"] == "ADMIN"

    # Cannot demote the last active admin.
    assert cli.main(["demote-admin", "alice@example.com"]) == 1
    assert users["alice@example.com"]["role"] == "ADMIN"

    # Promote Bob, then demote Alice succeeds.
    assert cli.main(["promote-admin", "bob@example.com"]) == 0
    assert cli.main(["demote-admin", "alice@example.com"]) == 0
    assert users["alice@example.com"]["role"] == "USER"
    assert cli.main(["list-admins"]) == 0
    assert "bob@example.com" in capsys.readouterr().out
    config.reset_settings_cache()
