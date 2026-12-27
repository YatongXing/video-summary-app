"""Model provider configuration routes (video processing & ASR models)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.services import auth_service, model_provider_service

router = APIRouter(prefix="/models")


class CreateProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str = Field(default="personal", pattern="^(global|personal)$")
    category: str = Field(pattern="^(video|asr)$")
    name: str = Field(min_length=1, max_length=64)
    protocol: str | None = Field(default=None, pattern="^(openai_compat|dashscope_filetrans)$")
    base_url: str = Field(default="", max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    supports_vision: StrictBool = True
    discovered_models: list[str] | None = None
    selected_models: list[str] | None = None


class UpdateProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=64)
    protocol: str | None = Field(default=None, pattern="^(openai_compat|dashscope_filetrans)$")
    base_url: str | None = Field(default=None, max_length=512)
    api_key: str | None = Field(default=None, max_length=512)
    supports_vision: StrictBool | None = None
    discovered_models: list[str] | None = None
    selected_models: list[str] | None = None


class ToggleProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


@router.get("/providers")
def list_providers_route(user: auth_service.Principal = Depends(auth_service.current_user)):
    return {"providers": model_provider_service.list_providers(user.id, user.role)}


@router.post("/providers", status_code=201)
def create_provider_route(
    data: CreateProviderRequest,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    return model_provider_service.create_provider(
        user.id,
        user.role,
        scope=data.scope,
        category=data.category,
        name=data.name,
        protocol=data.protocol,
        base_url=data.base_url,
        api_key=data.api_key,
        supports_vision=data.supports_vision,
        discovered_models=data.discovered_models,
        selected_models=data.selected_models,
    )


@router.patch("/providers/{provider_id}")
def update_provider_route(
    provider_id: str,
    data: UpdateProviderRequest,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    return model_provider_service.update_provider(
        user.id,
        user.role,
        provider_id,
        data.model_dump(exclude_unset=True),
    )


@router.post("/providers/{provider_id}/toggle")
def toggle_provider_route(
    provider_id: str,
    data: ToggleProviderRequest,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    return model_provider_service.toggle_provider(user.id, user.role, provider_id, data.enabled)


@router.post("/providers/{provider_id}/test")
def test_provider_route(
    provider_id: str,
    data: UpdateProviderRequest | None = None,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    updates = data.model_dump(exclude_unset=True) if data is not None else None
    return model_provider_service.test_provider(user.id, user.role, provider_id, updates)


@router.delete("/providers/{provider_id}", status_code=204)
def delete_provider_route(
    provider_id: str,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    model_provider_service.delete_provider(user.id, user.role, provider_id)
    return Response(status_code=204)


@router.get("/available")
def available_models_route(user: auth_service.Principal = Depends(auth_service.current_user)):
    return model_provider_service.list_available_models_for_user(user.id, user.role)
