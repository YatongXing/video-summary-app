"""Task management and user quota routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from app.services import auth_service, cleanup_service, quota_service, task_service

router = APIRouter()


class RetryBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_key: UUID


@router.get("/quota")
def quota_route(user: auth_service.Principal = Depends(auth_service.current_user)):
    return quota_service.get_quota(user.id)


@router.get("/tasks")
def list_tasks_route(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    filename: str = Query(""),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    return task_service.list_tasks(user.id, limit, offset, filename)


@router.get("/tasks/{task_id}")
def get_task_route(task_id: UUID, user: auth_service.Principal = Depends(auth_service.current_user)):
    return task_service.get_task(task_id, user.id)


@router.post("/tasks/{task_id}/cancel")
def cancel_task_route(task_id: UUID, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    return task_service.cancel_task(task_id, user.id)


@router.post("/tasks/{task_id}/retry")
def retry_task_route(task_id: UUID, body: RetryBody, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    return task_service.request_retry(task_id, user.id, str(body.request_key), "USER")


@router.delete("/tasks/{task_id}", status_code=202)
def delete_task_route(task_id: UUID, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    return cleanup_service.request_delete(task_id, user.id)
