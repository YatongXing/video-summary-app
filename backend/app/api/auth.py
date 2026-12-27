"""Authentication and single-session routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core import security
from app.services import auth_service

router = APIRouter(prefix="/auth")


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


@router.post("/register", status_code=201)
def register(data: Registration, request: Request, response: Response):
    return auth_service.register_user(
        request,
        response,
        email=data.email,
        password=data.password,
        username=data.username,
        language_preference=data.language_preference,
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
        "user": {
            "id": str(user.id),
            "email": user.email,
            "username": user.username,
            "role": user.role,
            "theme_preference": user.theme_preference,
            "language_preference": user.language_preference,
        },
        "csrf_token": security.csrf_token(request.cookies[auth_service.COOKIE_NAME]),
    }


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response):
    auth_service.logout_account(request, response)
