"""Task result, Markdown export, and video streaming routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.services import auth_service, result_service

router = APIRouter()


@router.get("/tasks/{task_id}/result")
def result_route(
    task_id: UUID,
    language: str | None = Query(None, pattern="^(zh|en)$"),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    return result_service.get_result(task_id, user.id, language, display_only=True)


@router.get("/tasks/{task_id}/export")
def export_route(
    task_id: UUID,
    language: str | None = Query(None, pattern="^(zh|en)$"),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    return result_service.export_markdown(task_id, user.id, language)


@router.get("/tasks/{task_id}/video")
def video_route(
    task_id: UUID,
    request: Request,
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    return result_service.stream_video(task_id, user.id, request)
