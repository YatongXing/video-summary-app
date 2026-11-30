"""Authenticated deletion receipt route."""

from uuid import UUID

from fastapi import APIRouter, Depends

from app import cleanup
from app.auth import Principal, mutation_user

router = APIRouter()


@router.delete("/tasks/{task_id}", status_code=202)
def delete_task(task_id: UUID, user: Principal = Depends(mutation_user)):
    receipt = cleanup.request_delete(task_id, user.id)
    return {"id": receipt["id"], "task_id": receipt["task_id"], "accepted": True}
