"""Administrator metadata workspace routes (no user content access)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.core import security
from app.core.errors import AppError
from app.services import auth_service, redemption_service, task_service

router = APIRouter()


def _require_admin(user: auth_service.Principal) -> None:
    if user.role != "ADMIN":
        raise AppError("ADMIN_REQUIRED", "Administrator required", status=403)


class GenerateCodesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    count: int = Field(default=1, ge=1, le=100)
    credits: int = Field(ge=1, le=100000)
    max_uses: int = Field(default=1, ge=1, le=100000)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    note: str = Field(default="", max_length=200)


class AdminGrantCreditsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    bucket: Literal["PAID", "TRIAL"] = "PAID"
    delta: int = Field(ge=-100000, le=100000)
    note: str = Field(default="", max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=120)


@router.get("/admin/tasks")
def admin_tasks_route(
    request: Request,
    task_id: str = Query(""),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    source_ip = security.client_ip(request)
    return task_service.list_admin_tasks(user.id, user.role, source_ip, task_id=task_id, limit=limit, offset=offset)


@router.get("/admin/codes")
def admin_list_codes(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    _require_admin(user)
    response.headers["Cache-Control"] = "no-store"
    return redemption_service.list_codes(limit=limit, offset=offset)


@router.post("/admin/codes", status_code=201)
def admin_generate_codes(
    data: GenerateCodesRequest,
    response: Response,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    _require_admin(user)
    response.headers["Cache-Control"] = "no-store"
    codes = redemption_service.generate_codes(
        count=data.count,
        credits=data.credits,
        max_uses=data.max_uses,
        expires_in_days=data.expires_in_days,
        note=data.note,
        created_by_user_id=user.id,
    )
    return {"codes": codes}


@router.post("/admin/codes/{code_id}/disable")
def admin_disable_code(
    code_id: UUID,
    response: Response,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    _require_admin(user)
    response.headers["Cache-Control"] = "no-store"
    return redemption_service.disable_code(code_id)


@router.get("/admin/users")
def admin_list_users(
    response: Response,
    q: str = Query("", max_length=128),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    _require_admin(user)
    response.headers["Cache-Control"] = "no-store"
    return redemption_service.admin_list_users(query=q, limit=limit, offset=offset)


@router.post("/admin/users/{user_id}/credits")
def admin_grant_credits(
    user_id: UUID,
    data: AdminGrantCreditsRequest,
    response: Response,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    _require_admin(user)
    response.headers["Cache-Control"] = "no-store"
    return redemption_service.admin_grant_credits(
        user_id=user_id,
        bucket=data.bucket,
        delta=data.delta,
        note=data.note,
        actor_id=user.id,
        idempotency_key=data.idempotency_key,
    )
