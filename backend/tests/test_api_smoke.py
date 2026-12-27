"""Smoke tests for FastAPI app routes, public config, and single-session auth."""

import logging

from fastapi.testclient import TestClient

from app.core import config
from app.main import _configure_logging, create_app


def test_health_and_public_config():
    client = TestClient(create_app())
    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.json() == {"status": "alive"}

    cfg = client.get("/config/public")
    assert cfg.status_code == 200
    data = cfg.json()
    assert "default_model" not in data
    assert "available_models" not in data
    assert "default_asr_model" not in data
    assert "available_asr_models" not in data
    assert "supported_extensions" in data
    assert ".mkv" in data["supported_extensions"]
    assert ".webm" in data["supported_extensions"]
    assert "enabled_platforms" in data
    assert any(p["id"] == "bilibili" for p in data["enabled_platforms"])
    assert any(p["id"] == "youtube" for p in data["enabled_platforms"])
    assert data["youtube_import_enabled"] is True


def test_removed_multi_account_routes_return_404():
    client = TestClient(create_app())
    assert client.get("/auth/accounts").status_code == 404
    assert client.post("/auth/switch", json={"user_id": "00000000-0000-0000-0000-000000000000"}).status_code == 404


def test_unauthenticated_routes_return_401():
    client = TestClient(create_app())
    assert client.get("/auth/me").status_code == 401
    assert client.get("/tasks").status_code == 401
    assert client.get("/quota").status_code == 401
    assert client.post("/inputs/url", json={"url": "https://www.bilibili.com/video/BV1xx411c7mD/", "rights_confirmed": True}).status_code == 401


def test_configure_logging_sets_info_without_duplicate_handlers():
    app_logger = logging.getLogger("app")
    prev_level = app_logger.level
    prev_handlers = list(app_logger.handlers)
    try:
        app_logger.setLevel(logging.WARNING)
        create_app()
        assert app_logger.level <= logging.INFO
        count_after_first = len(app_logger.handlers)
        _configure_logging()
        create_app()
        assert len(app_logger.handlers) == count_after_first
    finally:
        app_logger.setLevel(prev_level)
        app_logger.handlers[:] = prev_handlers


def test_origin_proxy_secret_middleware_and_health_bypass(monkeypatch):
    monkeypatch.setenv("ORIGIN_PROXY_SECRET", "top-secret-proxy-value")
    config.reset_settings_cache()
    try:
        client = TestClient(create_app())
        assert client.get("/health/live").status_code == 200
        denied = client.get("/config/public")
        assert denied.status_code == 403
        assert denied.json()["code"] == "ORIGIN_AUTH_REQUIRED"
        wrong = client.get("/config/public", headers={"X-Origin-Proxy-Secret": "wrong"})
        assert wrong.status_code == 403
        allowed = client.get("/config/public", headers={"X-Origin-Proxy-Secret": "top-secret-proxy-value"})
        assert allowed.status_code == 200
    finally:
        config.reset_settings_cache()


def test_lifespan_retries_migrations_and_fails_fast(monkeypatch):
    import pytest
    from app import main as main_mod

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/db")
    monkeypatch.setenv("AUTH_COOKIE_SECURE", "false")
    config.reset_settings_cache()
    attempts = 0

    def _boom():
        nonlocal attempts
        attempts += 1
        raise RuntimeError("pg down")

    monkeypatch.setattr(main_mod.migrations, "ensure_migrated", _boom)
    monkeypatch.setattr(main_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(main_mod.cleanup_service, "cleanup_stale_work_dirs", lambda _d: 0)
    try:
        with pytest.raises(RuntimeError, match="pg down"):
            with TestClient(create_app()):
                pass
        assert attempts == 3
    finally:
        config.reset_settings_cache()
