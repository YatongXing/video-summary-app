"""Liveness and readiness probe routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.core import database, migrations, storage
from app.core.config import get_settings

router = APIRouter(prefix="/health")


@router.get("/live")
def live() -> dict[str, str]:
    return {"status": "alive"}


@router.get("/ready")
def ready() -> dict[str, str]:
    settings = get_settings()
    if not settings.database_url:
        raise HTTPException(status_code=503, detail="dependencies unavailable")
    try:
        with database.connect(bounded=True) as connection:
            connection.execute("SELECT 1")
            if not migrations.migrations_ready(connection=connection):
                raise HTTPException(status_code=503, detail="dependencies unavailable")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="dependencies unavailable") from None
    if not storage.object_store_ready():
        raise HTTPException(status_code=503, detail="dependencies unavailable")
    return {"status": "ready"}
