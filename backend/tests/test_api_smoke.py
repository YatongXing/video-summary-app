"""Smoke tests for FastAPI app routes, public config, and single-session auth."""

from fastapi.testclient import TestClient

from app.main import create_app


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
