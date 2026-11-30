"""Retired HTTP 410 tombstone endpoints (consents, support requests, admin content, deletion UI)."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from app import database
from app.auth import Principal, current_user, mutation_user
from app.content_auth import session

router = APIRouter()


def _retired_support(user: Principal, role: str | None = None):
    with database.connect(bounded=True) as connection:
        session(connection, user, role)
    raise HTTPException(410, "Support authorization retired")


def _retired_purpose(user: Principal, role: str | None = None):
    if role is not None:
        with database.connect(bounded=True) as connection:
            session(connection, user, role)
    raise HTTPException(410, "Purpose authorization retired")


@router.get("/tasks/{task_id}/consents")
def list_consents(task_id: UUID, user: Principal = Depends(current_user)):
    raise HTTPException(410, "Purpose authorization retired")


@router.post("/tasks/{task_id}/consents")
def grant_consent(task_id: UUID, user: Principal = Depends(mutation_user)):
    raise HTTPException(410, "Purpose authorization retired")


@router.delete("/tasks/{task_id}/consents/{consent_id}", status_code=204)
def revoke_consent(task_id: UUID, consent_id: UUID, user: Principal = Depends(mutation_user)):
    raise HTTPException(410, "Purpose authorization retired")


@router.get("/tasks/{task_id}/support-request")
def current_request(task_id: UUID, user: Principal = Depends(current_user)):
    _retired_support(user, "USER")


@router.post("/tasks/{task_id}/support-requests")
def create_request(task_id: UUID, user: Principal = Depends(mutation_user)):
    _retired_support(user, "USER")


@router.delete("/tasks/{task_id}/support-requests/{request_id}")
def revoke_request(task_id: UUID, request_id: UUID, user: Principal = Depends(mutation_user)):
    _retired_support(user, "USER")


@router.get("/admin/support-requests")
def list_requests(user: Principal = Depends(current_user)):
    _retired_support(user, "ADMIN")


@router.get("/admin/support-requests/{request_id}")
def resolve_request(request_id: UUID, user: Principal = Depends(current_user)):
    _retired_support(user, "ADMIN")


@router.delete("/admin/support-requests/{request_id}")
def dismiss_request(request_id: UUID, user: Principal = Depends(mutation_user)):
    _retired_support(user, "ADMIN")


@router.get("/admin/tasks/{task_id}/result")
def admin_result_route(task_id: UUID, user: Principal = Depends(current_user)):
    _retired_purpose(user, "ADMIN")


@router.get("/admin/tasks/{task_id}/export")
def admin_export_route(task_id: UUID, user: Principal = Depends(current_user)):
    _retired_purpose(user, "ADMIN")


@router.get("/admin/tasks/{task_id}/video")
def admin_video_route(task_id: UUID, user: Principal = Depends(current_user)):
    _retired_purpose(user, "ADMIN")


@router.get("/admin/support-requests/{request_id}/result")
def support_result_route(request_id: UUID, user: Principal = Depends(current_user)):
    _retired_purpose(user, "ADMIN")


@router.get("/admin/support-requests/{request_id}/export")
def support_export_route(request_id: UUID, user: Principal = Depends(current_user)):
    _retired_purpose(user, "ADMIN")


@router.get("/admin/support-requests/{request_id}/video")
def support_video_route(request_id: UUID, user: Principal = Depends(current_user)):
    _retired_purpose(user, "ADMIN")


@router.get("/deletions")
def deletions(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: Principal = Depends(current_user),
):
    raise HTTPException(410, "Deletion history retired")


@router.get("/admin/cleanup-jobs")
def admin_jobs(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    user: Principal = Depends(current_user),
):
    if user.role != "ADMIN":
        raise HTTPException(403, "Administrator required")
    raise HTTPException(410, "Cleanup management retired")


@router.post("/admin/cleanup-jobs/{job_id}/retry", status_code=202)
def retry_cleanup_job(job_id: UUID, user: Principal = Depends(mutation_user)):
    if user.role != "ADMIN":
        raise HTTPException(403, "Administrator required")
    raise HTTPException(410, "Cleanup management retired")
