"""Universal S3-compatible object store client (RustFS, MinIO, R2, OSS, AWS S3)."""

from __future__ import annotations

import logging
from pathlib import Path
import time

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import get_settings
from app.core.errors import InputError

logger = logging.getLogger(__name__)

_NOT_FOUND_CODES = frozenset({"404", "NoSuchBucket", "NoSuchKey", "NotFound"})
_ALREADY_EXISTS_CODES = frozenset({"BucketAlreadyOwnedByYou", "BucketAlreadyExists"})


def _validate_object_key(key: str) -> str:
    if (
        not isinstance(key, str)
        or not key
        or key.startswith("/")
        or "\\" in key
        or not key.isprintable()
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in key)
        or any(segment == ".." for segment in key.split("/"))
    ):
        raise ValueError("Invalid object storage key")
    return key


def _build_client(
    connect_timeout: int = 10,
    read_timeout: int = 60,
    *,
    max_attempts: int = 2,
    endpoint_url: str | None = None,
    signature_version: str | None = None,
):
    settings = get_settings()
    config_kwargs: dict = {
        "connect_timeout": connect_timeout,
        "read_timeout": read_timeout,
        "retries": {"max_attempts": max_attempts},
        "s3": {"addressing_style": settings.s3_addressing_style},
        # Required for Cloudflare R2 & S3-compatible stores with boto3>=1.36 / botocore>=1.36.
        "request_checksum_calculation": "when_required",
        "response_checksum_validation": "when_required",
    }
    if signature_version:
        config_kwargs["signature_version"] = signature_version
    kwargs = {
        "region_name": settings.s3_region,
        "config": Config(**config_kwargs),
    }
    resolved_endpoint = settings.s3_endpoint_url if endpoint_url is None else endpoint_url
    if resolved_endpoint:
        kwargs["endpoint_url"] = resolved_endpoint
    if settings.s3_access_key:
        kwargs["aws_access_key_id"] = settings.s3_access_key
    if settings.s3_secret_key:
        kwargs["aws_secret_access_key"] = settings.s3_secret_key
    return boto3.client("s3", **kwargs)


def _build_public_client():
    settings = get_settings()
    public_endpoint = settings.s3_public_endpoint_url or settings.s3_endpoint_url
    return _build_client(
        connect_timeout=3,
        read_timeout=10,
        max_attempts=1,
        endpoint_url=public_endpoint,
        signature_version="s3v4",
    )


def generate_presigned_put_url(
    key: str,
    *,
    content_type: str,
    expires_seconds: int,
    content_length: int | None = None,
) -> str:
    safe_key = _validate_object_key(key)
    params: dict = {
        "Bucket": bucket(),
        "Key": safe_key,
        "ContentType": content_type,
    }
    if content_length is not None and content_length > 0:
        params["ContentLength"] = int(content_length)
    return _build_public_client().generate_presigned_url(
        "put_object",
        Params=params,
        ExpiresIn=expires_seconds,
    )


def object_metadata(key: str) -> dict | None:
    safe_key = _validate_object_key(key)
    try:
        return client(bounded=True).head_object(Bucket=bucket(), Key=safe_key)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _NOT_FOUND_CODES:
            return None
        raise


def client(*, bounded: bool = False):
    if bounded:
        return _build_client(connect_timeout=3, read_timeout=10, max_attempts=1)
    return _build_client(connect_timeout=10, read_timeout=60, max_attempts=2)


def bucket() -> str:
    return get_settings().s3_bucket


def ensure_bucket(target_bucket: str | None = None) -> bool:
    """Create the bucket if missing; tolerate providers where bucket already exists."""
    s3 = client(bounded=True)
    name = bucket() if target_bucket is None else target_bucket
    try:
        s3.head_bucket(Bucket=name)
        return False
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code not in _NOT_FOUND_CODES:
            raise
    try:
        s3.create_bucket(Bucket=name)
        return True
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _ALREADY_EXISTS_CODES:
            return False
        raise


def object_store_ready() -> bool:
    """Universal S3 readiness probe using head_bucket (works across RustFS, MinIO, R2, OSS, AWS S3)."""
    settings = get_settings()
    if not settings.s3_bucket or not (settings.s3_endpoint_url or settings.s3_access_key):
        return False
    try:
        client(bounded=True).head_bucket(Bucket=settings.s3_bucket)
        return True
    except Exception:
        return False


def upload_file(
    path: Path,
    key: str,
    *,
    content_type: str | None = None,
    deadline: float | None = None,
    cancelled=None,
) -> None:
    safe_key = _validate_object_key(key)
    s3 = client()
    target = bucket()
    if deadline is None:
        deadline = time.monotonic() + 1800

    def progress(_bytes: int) -> None:
        if cancelled is not None and cancelled.is_set():
            raise InputError("IMPORT_CANCELLED", "导入已中断。", 499)
        if time.monotonic() > deadline:
            raise TimeoutError("Object upload timeout")

    extra_args = {"ContentType": content_type} if content_type else None
    progress(0)
    s3.upload_file(
        str(path),
        target,
        safe_key,
        ExtraArgs=extra_args,
        Callback=progress,
        Config=TransferConfig(
            multipart_threshold=16 * 1024 * 1024,
            multipart_chunksize=16 * 1024 * 1024,
            use_threads=False,
        ),
    )


def download_file(key: str, path: Path, *, max_bytes: int, checkpoint=None, deadline: float | None = None) -> int:
    safe_key = _validate_object_key(key)
    s3 = client()
    response = s3.get_object(Bucket=bucket(), Key=safe_key)
    body = response["Body"]
    expected = response.get("ContentLength")
    total = 0
    limit_deadline = deadline if deadline is not None else time.monotonic() + 1800
    try:
        if type(expected) is not int or not 0 < expected <= max_bytes:
            raise ValueError("Stored object size out of bounds")
        with path.open("xb") as target:
            while True:
                if checkpoint is not None:
                    checkpoint()
                if time.monotonic() > limit_deadline:
                    raise TimeoutError("Object download timeout")
                chunk = body.read(min(1024 * 1024, max_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Stored object exceeded byte limit")
                target.write(chunk)
        if total != expected:
            raise ValueError("Stored object download incomplete")
        return total
    finally:
        body.close()


def put_bytes(key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
    safe_key = _validate_object_key(key)
    client(bounded=True).put_object(Bucket=bucket(), Key=safe_key, Body=data, ContentType=content_type)


def head_object(key: str) -> dict:
    safe_key = _validate_object_key(key)
    return client().head_object(Bucket=bucket(), Key=safe_key)


def get_object_range(key: str, start: int, end: int):
    safe_key = _validate_object_key(key)
    return client().get_object(Bucket=bucket(), Key=safe_key, Range=f"bytes={start}-{end}")["Body"]


def delete_object(key: str) -> bool:
    """Idempotently delete an object; return True when deleted or already absent."""
    safe_key = _validate_object_key(key)
    try:
        client(bounded=True).delete_object(Bucket=bucket(), Key=safe_key)
        return True
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        if code in _NOT_FOUND_CODES:
            return True
        logger.warning("Failed to delete S3 object key=%s code=%s", safe_key, code)
        return False
    except BotoCoreError as exc:
        logger.warning("Failed to delete S3 object key=%s err=%s", safe_key, type(exc).__name__)
        return False
