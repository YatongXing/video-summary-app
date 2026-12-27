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
            if "SET role = 'ADMIN'" in s:
                row = users.get(params[0])
                if row and row["disabled_at"] is None:
                    row["role"] = "ADMIN"
                    return _Cur(row=dict(row))
                return _Cur(row=None)
            if "SELECT id, email_normalized FROM users WHERE role = 'ADMIN'" in s:
                return _Cur(rows=[dict(r) for r in users.values() if r["role"] == "ADMIN" and r["disabled_at"] is None])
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
