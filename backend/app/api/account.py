"""Account profile, credentials, preferences, and deletion routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core import security
from app.services import account_service, auth_service, redemption_service

router = APIRouter(prefix="/account")


class UsernameUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(max_length=64)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str) -> str:
        return security.normalize_username(value)


class EmailUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return security.normalize_email(value)


class PasswordUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class PreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    theme_preference: Literal["system", "light", "gray", "black"] | None = None
    language_preference: Literal["zh", "en"] | None = None

    @model_validator(mode="after")
    def require_at_least_one(self):
        if self.theme_preference is None and self.language_preference is None:
            raise ValueError("At least one preference must be provided")
        return self


class AccountDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=128)


class RedeemCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, max_length=64)


@router.patch("/username")
def update_username(data: UsernameUpdate, response: Response, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    return account_service.update_username(user, data.username, response)


@router.patch("/email")
def update_email(data: EmailUpdate, request: Request, response: Response, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    return account_service.update_email(user, data.current_password, data.email, request, response)


@router.patch("/password", status_code=204)
def update_password(data: PasswordUpdate, request: Request, response: Response, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    account_service.update_password(user, data.current_password, data.new_password, request, response)


@router.patch("/preferences")
def update_preferences(data: PreferencesUpdate, response: Response, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    return account_service.update_preferences(
        user,
        theme_preference=data.theme_preference,
        language_preference=data.language_preference,
        response=response,
    )


@router.delete("", status_code=204)
def delete_account(data: AccountDeleteRequest, request: Request, response: Response, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    account_service.delete_account(user, data.current_password, request, response)


@router.post("/redeem")
def redeem_code(
    data: RedeemCodeRequest,
    request: Request,
    response: Response,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    response.headers["Cache-Control"] = "no-store"
    return redemption_service.redeem_code(request, user, data.code)


@router.get("/credits")
def account_credits(
    response: Response,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0, le=10000),
    user: auth_service.Principal = Depends(auth_service.current_user),
):
    response.headers["Cache-Control"] = "no-store"
    return redemption_service.get_account_credits(user.id, limit=limit, offset=offset)
