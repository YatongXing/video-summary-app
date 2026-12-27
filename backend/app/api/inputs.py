"""Local video upload and async pluggable URL submission routes."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from urllib.parse import unquote
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from starlette.concurrency import run_in_threadpool

from app.core import security
from app.core.config import get_settings
from app.core.errors import AppError, InputError
from app.services import auth_service, ingest_service

router = APIRouter(prefix="/inputs")


class UrlImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=4096)
    rights_confirmed: StrictBool
    model: str | None = None
    model_provider_id: str | None = None
    asr_model: str | None = None
    asr_provider_id: str | None = None
    combine_visual: StrictBool = False
    output_language: str = "zh"
    note_style: str = "detailed"
    extra_prompt: str = ""


class PresignUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=2048)
    declared_bytes: int = Field(gt=0)
    content_type: str | None = Field(default=None, max_length=128)
    rights_confirmed: StrictBool


class CompleteUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent_id: UUID
    model: str | None = None
    model_provider_id: str | None = None
    asr_model: str | None = None
    asr_provider_id: str | None = None
    combine_visual: StrictBool = False
    output_language: str = "zh"
    note_style: str = "detailed"
    extra_prompt: str = ""


@router.post("/local/presign", status_code=201)
def presign_local_upload(
    data: PresignUploadRequest,
    request: Request,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    if data.rights_confirmed is not True:
        raise InputError("RIGHTS_REQUIRED", "请先确认拥有上传和处理授权。", 400)
    source_ip = security.client_ip(request)
    return ingest_service.create_presigned_upload(
        user.id,
        filename=data.filename,
        declared_bytes=data.declared_bytes,
        content_type=data.content_type,
        source_ip=source_ip,
    )


@router.post("/local/complete", status_code=201)
async def complete_local_upload(
    data: CompleteUploadRequest,
    user: auth_service.Principal = Depends(auth_service.mutation_user),
):
    return await run_in_threadpool(
        ingest_service.complete_presigned_upload,
        user.id,
        data.intent_id,
        requested_model=data.model,
        requested_model_provider_id=data.model_provider_id,
        requested_asr_model=data.asr_model,
        requested_asr_provider_id=data.asr_provider_id,
        user_role=user.role,
        combine_visual=data.combine_visual,
        output_language=data.output_language,
        note_style=data.note_style,
        extra_prompt=data.extra_prompt,
    )


@router.post("/upload", status_code=201)
async def upload_local(request: Request, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    settings = get_settings()
    if not settings.legacy_direct_upload_enabled:
        raise AppError("LEGACY_UPLOAD_DISABLED", "直接上传已关闭，请使用预签名直传。", status=403)
    if request.headers.get("x-upload-authorized") != "true":
        raise InputError("RIGHTS_REQUIRED", "请先确认拥有上传和处理授权。", 400)

    raw_extra = request.headers.get("x-note-extra-prompt", "")
    try:
        decoded_extra = unquote(raw_extra, errors="strict") if raw_extra else ""
    except UnicodeError:
        raise InputError("INVALID_EXTRA_PROMPT", "自定义补充要求编码无效。", 400) from None

    filename = ingest_service.safe_filename(request.headers.get("x-video-filename", "video"))
    requested_model = request.headers.get("x-video-model")
    requested_model_provider_id = request.headers.get("x-video-model-provider")
    requested_asr_model = request.headers.get("x-asr-model")
    requested_asr_provider_id = request.headers.get("x-asr-model-provider")
    output_language = request.headers.get("x-note-language", "zh")
    note_style = request.headers.get("x-note-style", "detailed")
    combine_visual = request.headers.get("x-combine-visual") == "true"

    length_header = request.headers.get("content-length")
    expected_length: int | None = None
    if length_header:
        try:
            expected_length = int(length_header)
            if expected_length < 0:
                raise ValueError()
            if expected_length > settings.media_max_bytes:
                raise InputError("FILE_TOO_LARGE", "单个视频不能超过 2 GB。", 413)
        except ValueError:
            raise InputError("INVALID_MEDIA", "上传长度无效。", 400) from None

    settings.work_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="upload-", dir=settings.work_dir) as tmp:
        temp_path = Path(tmp) / "upload.bin"
        total = 0
        try:
            async with asyncio.timeout(settings.import_upload_timeout_seconds):
                with temp_path.open("xb") as target:
                    async for chunk in request.stream():
                        total += len(chunk)
                        if total > settings.media_max_bytes:
                            raise InputError("FILE_TOO_LARGE", "单个视频不能超过 2 GB。", 413)
                        target.write(chunk)
            if expected_length is not None and total != expected_length:
                raise InputError("INVALID_MEDIA", "视频上传不完整。", 400)
            return await run_in_threadpool(
                ingest_service.finalize_local_upload,
                user.id,
                temp_path,
                filename,
                requested_model=requested_model,
                requested_model_provider_id=requested_model_provider_id,
                requested_asr_model=requested_asr_model,
                requested_asr_provider_id=requested_asr_provider_id,
                user_role=user.role,
                combine_visual=combine_visual,
                output_language=output_language,
                note_style=note_style,
                extra_prompt=decoded_extra,
            )
        except InputError:
            raise
        except TimeoutError:
            raise InputError("IMPORT_TIMEOUT", "视频上传超时，请稍后重试。", 408) from None


@router.post("/url", status_code=201)
def submit_url(data: UrlImportRequest, user: auth_service.Principal = Depends(auth_service.mutation_user)):
    if data.rights_confirmed is not True:
        raise InputError("RIGHTS_REQUIRED", "请先确认拥有导入和处理授权。", 400)
    return ingest_service.submit_url_task(
        user.id,
        data.url,
        combine_visual=data.combine_visual,
        requested_model=data.model,
        requested_model_provider_id=data.model_provider_id,
        requested_asr_model=data.asr_model,
        requested_asr_provider_id=data.asr_provider_id,
        user_role=user.role,
        output_language=data.output_language,
        note_style=data.note_style,
        extra_prompt=data.extra_prompt,
    )
