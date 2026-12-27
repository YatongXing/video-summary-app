"""Liveness and readiness probe routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.core import database, migrations, storage

router = APIRouter(prefix="/health")


@router.get("/live")
def live() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/ready")
def ready() -> dict[str, str]:
    if not database.database_ready() or not migrations.migrations_ready() or not storage.object_store_ready():
        raise HTTPException(status_code=503, detail="dependencies unavailable")
    return {"status": "ready"}
