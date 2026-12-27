"""FastAPI application entry point and router composition."""

from __future__ import annotations

from contextlib import asynccontextmanager
import hmac
import logging
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
import psycopg

from app.api import account, admin, auth, health, inputs, models, public, results, tasks
from app.core import database, migrations, storage
from app.core.config import get_settings, validate_settings
from app.core.errors import AppError
from app.services import cleanup_service

logger = logging.getLogger(__name__)


def _configure_logging() -> None:
    root_logger = logging.getLogger()
    app_logger = logging.getLogger("app")
    if app_logger.level == logging.NOTSET or app_logger.level > logging.INFO:
        app_logger.setLevel(logging.INFO)
    if not root_logger.handlers and not app_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        app_logger.addHandler(handler)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    validate_settings(settings)
    if settings.database_url:
        last_exc: Exception | None = None
        for attempt, delay in enumerate((1.0, 2.0, 0.0), start=1):
            try:
                migrations.ensure_migrated()
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                logger.error("Startup migration attempt %d/3 failed: %s", attempt, type(exc).__name__)
                if delay > 0:
                    time.sleep(delay)
        if last_exc is not None:
            raise last_exc
    if settings.s3_endpoint_url or settings.s3_access_key:
        try:
            storage.ensure_bucket()
        except Exception as exc:
            logger.warning("Startup bucket check deferred: %s", type(exc).__name__)
    try:
        cleanup_service.cleanup_stale_work_dirs(settings.work_dir)
    except Exception as exc:
        logger.warning("Startup work dir cleanup failed: %s", type(exc).__name__)
    try:
        yield
    finally:
        database.close_pool()


def create_app() -> FastAPI:
    _configure_logging()
    settings = get_settings()
    application = FastAPI(
        title="Video Summary App",
        version="2.2.1",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    if settings.auth_allowed_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.auth_allowed_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["*"],
        )

    @application.middleware("http")
    async def origin_proxy_guard(request: Request, call_next):
        secret = get_settings().origin_proxy_secret
        if secret and not request.url.path.startswith("/health/"):
            supplied = request.headers.get("x-origin-proxy-secret", "")
            if not hmac.compare_digest(supplied.encode("utf-8"), secret.encode("utf-8")):
                return JSONResponse(
                    {"code": "ORIGIN_AUTH_REQUIRED", "detail": "Origin access denied"},
                    status_code=403,
                )
        return await call_next(request)

    @application.middleware("http")
    async def no_store_private(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith(("/auth/", "/account", "/tasks", "/quota", "/admin/", "/inputs/", "/models")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @application.exception_handler(AppError)
    async def app_error_handler(_request: Request, error: AppError):
        return JSONResponse(
            {"code": error.code, "detail": error.detail},
            status_code=error.status,
            headers=error.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def validation_error_handler(_request: Request, _error: RequestValidationError):
        # Never echo submitted passwords or raw payloads in validation errors.
        return JSONResponse({"code": "INVALID_REQUEST", "detail": "Invalid request"}, status_code=422)

    @application.exception_handler(psycopg.Error)
    async def db_error_handler(_request: Request, _error: psycopg.Error):
        return JSONResponse({"code": "DEPENDENCY_UNAVAILABLE", "detail": "Service temporarily unavailable"}, status_code=503)

    application.include_router(health.router)
    application.include_router(public.router)
    application.include_router(auth.router)
    application.include_router(account.router)
    application.include_router(inputs.router)
    application.include_router(tasks.router)
    application.include_router(results.router)
    application.include_router(admin.router)
    application.include_router(models.router)
    return application


app = create_app()
