"""Authentication and single-session routes."""

from __future__ import annotations

import re

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core import security
from app.services import auth_service

router = APIRouter(prefix="/auth")
_CODE_RE = re.compile(r"^\d{6}$")


def _validate_code(value: str) -> str:
    cleaned = value.strip()
    if not _CODE_RE.fullmatch(cleaned):
        raise ValueError("Invalid verification code")
    return cleaned


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return security.normalize_email(value)


class Registration(Credentials):
    password: str = Field(min_length=8, max_length=128)
    username: str | None = Field(default=None, max_length=64)
    language_preference: str | None = Field(default=None, max_length=16)
    turnstile_token: str | None = Field(default=None, max_length=4096)

    @field_validator("username")
    @classmethod
    def valid_username(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return security.normalize_username(value)

    @field_validator("language_preference")
    @classmethod
    def valid_language(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return security.normalize_language(value)


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=6, max_length=16)

    @field_validator("code")
    @classmethod
    def valid_code(cls, value: str) -> str:
        return _validate_code(value)


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    turnstile_token: str | None = Field(default=None, max_length=4096)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return security.normalize_email(value)


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=254)
    code: str = Field(min_length=6, max_length=16)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        return security.normalize_email(value)

    @field_validator("code")
    @classmethod
    def valid_code(cls, value: str) -> str:
        return _validate_code(value)


@router.post("/register", status_code=201)
def register(data: Registration, request: Request, response: Response):
    return auth_service.register_user(
        request,
        response,
        email=data.email,
        password=data.password,
        username=data.username,
        language_preference=data.language_preference,
        turnstile_token=data.turnstile_token,
    )


@router.post("/login")
def login(data: Credentials, request: Request, response: Response):
    return auth_service.login_user(
        request,
        response,
        email=data.email,
        password=data.password,
    )


@router.get("/me")
def me(request: Request, response: Response, user: auth_service.Principal = Depends(auth_service.current_user)):
    response.headers["Cache-Control"] = "no-store"
    return {
        "user": auth_service.principal_json(user),
        "csrf_token": security.csrf_token(request.cookies[auth_service.COOKIE_NAME]),
    }


@router.post("/verify-email")
def verify_email(
    data: VerifyEmailRequest,
    request: Request,
    response: Response,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    return auth_service.verify_email_code(request, response, user, data.code)


@router.post("/resend-verification")
def resend_verification(
    request: Request,
    response: Response,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    return auth_service.resend_verification_code(request, response, user)


@router.post("/forgot-password")
def forgot_password(
    data: ForgotPasswordRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
):
    return auth_service.forgot_password(
        request,
        response,
        email=data.email,
        turnstile_token=data.turnstile_token,
        background_tasks=background_tasks,
    )


@router.post("/reset-password")
def reset_password(data: ResetPasswordRequest, request: Request, response: Response):
    return auth_service.reset_password(
        request,
        response,
        email=data.email,
        code=data.code,
        new_password=data.new_password,
    )


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    auth_service.logout_account(request, response)
