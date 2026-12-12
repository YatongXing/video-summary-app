"""Private S3 original assets and readiness checks. Never issues public or signed URLs."""

import hashlib
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

import boto3
from boto3.s3.transfer import TransferConfig
from botocore.config import Config
from botocore.exceptions import ClientError

from app import maintenance


def _s3_client(connect_timeout: int, read_timeout: int, *, retries: dict | None = None):
    return boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT_URL"],
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
        region_name="us-east-1",
        config=Config(
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            retries=retries or {"max_attempts": 2},
            s3={"addressing_style": "path"},
        ),
    )


def client(*, bounded: bool = False):
    if bounded:
        return _s3_client(3, 5, retries={"total_max_attempts": 1})
    return _s3_client(10, 60, retries={"max_attempts": 2})


def cleanup_client():
    return _s3_client(3, 10, retries={"total_max_attempts": 1})


def bucket() -> str:
    return os.getenv("S3_BUCKET", "video-summary-private")


def object_store_ready() -> bool:
    endpoint = os.environ.get("S3_ENDPOINT_URL")
    if not endpoint:
        return False

    health_url = endpoint.rstrip("/") + "/health"
    try:
        with urlopen(health_url, timeout=2) as response:
            return response.status == 200
    except (HTTPError, URLError, ValueError, TimeoutError):
        return False


def create_new_bucket(target_bucket: str | None = None) -> None:
    """Ensure the target bucket does not exist, then create it."""
    s3 = _s3_client(3, 5, retries={"max_attempts": 1})
    name = os.environ["S3_BUCKET"] if target_bucket is None else target_bucket
    try:
        s3.head_bucket(Bucket=name)
    except ClientError as exc:
        if str(exc.response["Error"]["Code"]) not in ("404", "NoSuchBucket", "NotFound"):
            raise
    else:
        raise ValueError("NEW_BUCKET_REQUIRED")
    s3.create_bucket(Bucket=name)


def ensure_bucket(target_bucket: str | None = None) -> bool:
    """Create the target bucket if missing; return True when created."""
    s3 = _s3_client(3, 5, retries={"max_attempts": 1})
    name = os.environ["S3_BUCKET"] if target_bucket is None else target_bucket
    try:
        s3.head_bucket(Bucket=name)
        return False
    except ClientError as exc:
        if str(exc.response["Error"]["Code"]) not in ("404", "NoSuchBucket", "NotFound"):
            raise
    try:
        s3.create_bucket(Bucket=name)
    except ClientError as create_exc:
        if str(create_exc.response["Error"]["Code"]) not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise
        return False
    return True


def put_original(path, key, *, deadline=None, cancelled=None):
    maintenance.ensure_open()
    s3 = client(bounded=True) if deadline is not None else client()
    try:
        s3.head_bucket(Bucket=bucket())
    except ClientError as error:
        if str(error.response["Error"]["Code"]) not in ("404", "NoSuchBucket", "NotFound"):
            raise
        try:
            s3.create_bucket(Bucket=bucket())
        except ClientError as create_error:
            if create_error.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                raise
    if deadline is None:
        deadline = time.monotonic() + 1800

    def progress(_bytes):
        maintenance.ensure_open()
        if cancelled is not None and cancelled.is_set():
            from app.media import InputError
            raise InputError("IMPORT_CANCELLED", "导入已中断。", 499)
        if time.monotonic() > deadline:
            raise TimeoutError("Object upload timeout")

    if s3.get_bucket_versioning(Bucket=bucket()).get("Status") in ("Enabled", "Suspended"):
        raise ValueError("Versioned content storage is not supported")
    maintenance.ensure_open()
    progress(0)
    s3.upload_file(
        str(path),
        bucket(),
        key,
        Callback=progress,
        Config=TransferConfig(
            multipart_threshold=16 * 1024 * 1024,
            multipart_chunksize=16 * 1024 * 1024,
            use_threads=False,
        ),
    )
    maintenance.ensure_open()


def put_bilibili_subtitles(key, data):
    maintenance.ensure_open()
    client(bounded=True).put_object(Bucket=bucket(), Key=key, Body=data, ContentType="application/json")
    maintenance.ensure_open()


def delete_original(key):
    maintenance.ensure_open()
    try:
        client().delete_object(Bucket=bucket(), Key=key)
    except ClientError as error:
        if str(error.response["Error"]["Code"]) not in ("404", "NoSuchBucket", "NoSuchKey", "NotFound"):
            raise


def backend_id():
    u = urlsplit(os.environ["S3_ENDPOINT_URL"])
    if u.username or u.password or u.query or u.fragment:
        raise ValueError("Invalid endpoint")
    normalized = u.scheme.lower() + "://" + u.netloc.lower() + u.path.rstrip("/")
    return "S3:" + hashlib.sha256(normalized.encode()).hexdigest()
