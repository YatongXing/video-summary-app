"""Administrator metadata workspace routes (no user content access)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from app.services import auth_service, task_service

router = APIRouter()


@router.get("/admin/tasks")
def admin_tasks_route(
    request: Request,
    task_id: str = Query(""),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    source_ip = request.client.host if request.client else "unknown"
    return task_service.list_admin_tasks(user.id, user.role, source_ip, task_id=task_id, limit=limit, offset=offset)
