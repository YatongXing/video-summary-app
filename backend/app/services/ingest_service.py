"""Ingestion service: fast local upload (ffprobe + S3) and instant async URL enqueue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from urllib.parse import unquote
from uuid import UUID, uuid4

from botocore.exceptions import BotoCoreError, ClientError
from psycopg.types.json import Jsonb

from app.ai.prompts import validate_note_preferences
from app.core import database, security, storage
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, InputError, NotFoundError, RateLimitError
from app.media.formats import SUPPORTED_EXTENSIONS, mime_for_filename
from app.media.probe import probe_media
from app.services import model_provider_service, quota_service
from app.sources.base import AUDIO_ONLY, FULL_MEDIA
from app.sources.registry import resolve_url

MAX_PENDING_UPLOAD_INTENTS = 10
MAX_PENDING_UPLOAD_BYTES_CAP = 4_000_000_000
PRESIGN_ACTOR_LIMIT_PER_MIN = 10
PRESIGN_SOURCE_LIMIT_PER_MIN = 20
TRIAL_RECENT_FAIL_WINDOW_MINUTES = 10
TRIAL_RECENT_FAIL_LIMIT = 3


def safe_filename(value: str) -> str:
    if len(value) > 2048:
        raise InputError("INVALID_FILENAME", "文件名无效。", 400)
    try:
        name = unquote(value, errors="strict").replace("\\", "/").split("/")[-1]
    except UnicodeError:
        raise InputError("INVALID_FILENAME", "文件名无效。", 400) from None
    cleaned = "".join(c for c in name if c.isprintable()).strip().strip(".")[:255]
    return cleaned or "video"


def finalize_local_upload(
    user_id,
    temp_path: Path,
    filename: str,
    *,
    requested_model: str | None = None,
    requested_model_provider_id: str | None = None,
    requested_asr_model: str | None = None,
    requested_asr_provider_id: str | None = None,
    user_role: str = "USER",
    combine_visual: bool = False,
    output_language: str = "zh",
    note_style: str = "detailed",
    extra_prompt: str = "",
) -> dict:
    """Fast ffprobe validation -> S3 upload -> DB task & asset registration."""
    lang, style, cleaned_extra = validate_note_preferences(output_language, note_style, extra_prompt)
    info = probe_media(temp_path, filename=filename)
    display_name = filename or f"imported-video.{info.container}"
    object_key = f"originals/{user_id}/{uuid4()}"
    effective_combine_visual = bool(combine_visual) or not info.has_audio
    evidence_mode = FULL_MEDIA if effective_combine_visual else AUDIO_ONLY

    with database.connect(bounded=True) as connection:
        user_row = connection.execute(
            "SELECT id, role, email_verified_at, trial_credits, paid_credits FROM users WHERE id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        model, model_pid = model_provider_service.validate_user_model_choice(
            connection, user_id, user_role, "video", requested_model, requested_model_provider_id
        )
        asr_model, asr_pid = model_provider_service.validate_user_model_choice(
            connection,
            user_id,
            user_role,
            "asr",
            requested_asr_model,
            requested_asr_provider_id,
            optional=True,
        )
        uses_global = quota_service.uses_global_provider(connection, model_pid, asr_pid)
        if user_row is not None:
            quota_service.check_enqueue_eligibility(
                user_row,
                uses_global=uses_global,
                duration_seconds=info.duration_seconds,
            )

    storage.upload_file(temp_path, object_key, content_type=mime_for_filename(display_name))
    try:
        with database.connect(bounded=True) as connection:
            connection.execute(
                "SELECT id FROM users WHERE id = %s FOR UPDATE",
                (user_id,),
            ).fetchone()
            model, model_pid = model_provider_service.validate_user_model_choice(
                connection, user_id, user_role, "video", requested_model, requested_model_provider_id
            )
            asr_model, asr_pid = model_provider_service.validate_user_model_choice(
                connection,
                user_id,
                user_role,
                "asr",
                requested_asr_model,
                requested_asr_provider_id,
                optional=True,
            )
            uses_global = quota_service.uses_global_provider(connection, model_pid, asr_pid)
            row = connection.execute(
                """INSERT INTO tasks (
                       user_id, source_type, combine_visual, display_filename, duration_seconds,
                       requested_model, requested_model_provider_id,
                       requested_asr_model, requested_asr_provider_id, evidence_mode,
                       output_language, note_style, extra_prompt, status, stage, submitted_at
                   ) VALUES (%s, 'LOCAL', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'QUEUED', 'QUEUED', clock_timestamp())
                   RETURNING id, status, stage, combine_visual, requested_model, requested_model_provider_id,
                             requested_asr_model, requested_asr_provider_id, output_language, note_style""",
                (
                    user_id,
                    effective_combine_visual,
                    display_name,
                    info.duration_seconds,
                    model,
                    model_pid,
                    asr_model,
                    asr_pid,
                    evidence_mode,
                    lang,
                    style,
                    cleaned_extra,
                ),
            ).fetchone()
            billing_bucket, billing_amount = quota_service.charge_for_task_enqueue(
                connection,
                user_id,
                row["id"],
                uses_global=uses_global,
                duration_seconds=info.duration_seconds,
                retry_count=0,
            )
            if billing_bucket != "NONE":
                connection.execute(
                    "UPDATE tasks SET billing_bucket=%s, billing_amount=%s WHERE id=%s",
                    (billing_bucket, billing_amount, row["id"]),
                )
            connection.execute(
                """INSERT INTO media_assets (task_id, user_id, asset_kind, storage_key, byte_size, has_audio)
                   VALUES (%s, %s, 'ORIGINAL', %s, %s, %s)""",
                (row["id"], user_id, object_key, temp_path.stat().st_size, info.has_audio),
            )
    except BaseException:
        storage.delete_object(object_key)
        raise

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "stage": row["stage"],
        "source_type": "LOCAL",
        "filename": display_name,
        "duration_seconds": info.duration_seconds,
        "has_audio": info.has_audio,
        "combine_visual": bool(row["combine_visual"]),
        "requested_model": row["requested_model"],
        "requested_model_provider_id": str(row["requested_model_provider_id"]) if row.get("requested_model_provider_id") else None,
        "requested_asr_model": row["requested_asr_model"],
        "requested_asr_provider_id": str(row["requested_asr_provider_id"]) if row.get("requested_asr_provider_id") else None,
        "output_language": row["output_language"],
        "note_style": row["note_style"],
        "billing_bucket": billing_bucket,
        "billing_amount": billing_amount,
    }


def _enforce_trial_recent_fail_limit(connection, user_id) -> None:
    fail_cutoff = datetime.now(timezone.utc) - timedelta(minutes=TRIAL_RECENT_FAIL_WINDOW_MINUTES)
    recent_fails = int(
        connection.execute(
            """SELECT count(*) AS n FROM tasks
               WHERE user_id = %s AND billing_bucket = 'TRIAL'
                 AND status = 'FAILED' AND failure_category = 'USER_INPUT'
                 AND finished_at >= %s""",
            (user_id, fail_cutoff),
        ).fetchone()["n"]
    )
    if recent_fails >= TRIAL_RECENT_FAIL_LIMIT:
        raise RateLimitError(
            "TRIAL_RATE_LIMITED",
            "体验任务近期校验失败次数过多，请稍后再试或使用自带 API Key。",
            retry_after=TRIAL_RECENT_FAIL_WINDOW_MINUTES * 60,
        )


def submit_url_task(
    user_id,
    url: str,
    *,
    combine_visual: bool = False,
    requested_model: str | None = None,
    requested_model_provider_id: str | None = None,
    requested_asr_model: str | None = None,
    requested_asr_provider_id: str | None = None,
    user_role: str = "USER",
    output_language: str = "zh",
    note_style: str = "detailed",
    extra_prompt: str = "",
) -> dict:
    """Validate URL via pluggable SourceProvider registry and immediately enqueue an async task."""
    provider, parsed = resolve_url(url)
    lang, style, cleaned_extra = validate_note_preferences(output_language, note_style, extra_prompt)
    initial_evidence = FULL_MEDIA if combine_visual else AUDIO_ONLY

    with database.connect(bounded=True) as connection:
        user_row = connection.execute(
            "SELECT id, role, paid_credits FROM users WHERE id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        model, model_pid = model_provider_service.validate_user_model_choice(
            connection, user_id, user_role, "video", requested_model, requested_model_provider_id
        )
        asr_model, asr_pid = model_provider_service.validate_user_model_choice(
            connection,
            user_id,
            user_role,
            "asr",
            requested_asr_model,
            requested_asr_provider_id,
            optional=True,
        )
        uses_global = quota_service.uses_global_provider(connection, model_pid, asr_pid)
        if (
            uses_global
            and user_row is not None
            and user_row["role"] != "ADMIN"
            and int(user_row.get("paid_credits") or 0) <= 0
        ):
            _enforce_trial_recent_fail_limit(connection, user_id)
        row = connection.execute(
            """INSERT INTO tasks (
                   user_id, source_type, source_platform, source_url, source_meta,
                   combine_visual, display_filename, requested_model, requested_model_provider_id,
                   requested_asr_model, requested_asr_provider_id,
                   evidence_mode, output_language, note_style, extra_prompt, status, stage, submitted_at
               ) VALUES (%s, 'URL', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'QUEUED', 'QUEUED', clock_timestamp())
               RETURNING id, status, stage, requested_model, requested_model_provider_id,
                         requested_asr_model, requested_asr_provider_id, output_language, note_style""",
            (
                user_id,
                provider.platform,
                parsed.canonical_url,
                Jsonb(parsed.meta),
                bool(combine_visual),
                parsed.display_name,
                model,
                model_pid,
                asr_model,
                asr_pid,
                initial_evidence,
                lang,
                style,
                cleaned_extra,
            ),
        ).fetchone()
        billing_bucket, billing_amount = quota_service.charge_for_task_enqueue(
            connection,
            user_id,
            row["id"],
            uses_global=uses_global,
            duration_seconds=None,
            retry_count=0,
        )
        if billing_bucket != "NONE":
            connection.execute(
                "UPDATE tasks SET billing_bucket=%s, billing_amount=%s WHERE id=%s",
                (billing_bucket, billing_amount, row["id"]),
            )

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "stage": row["stage"],
        "source_type": "URL",
        "source_platform": provider.platform,
        "filename": parsed.display_name,
        "combine_visual": bool(combine_visual),
        "requested_model": row["requested_model"],
        "requested_model_provider_id": str(row["requested_model_provider_id"]) if row.get("requested_model_provider_id") else None,
        "requested_asr_model": row["requested_asr_model"],
        "requested_asr_provider_id": str(row["requested_asr_provider_id"]) if row.get("requested_asr_provider_id") else None,
        "output_language": row["output_language"],
        "note_style": row["note_style"],
        "billing_bucket": billing_bucket,
        "billing_amount": billing_amount,
    }


def _revert_intent_for_cleanup(intent_id, from_status: str) -> None:
    """Revert a failed-delete intent to already-expired PENDING so cleanup_service retries deleting it."""
    try:
        with database.connect(bounded=True) as connection:
            connection.execute(
                """UPDATE upload_intents
                   SET status = 'PENDING', expires_at = LEAST(expires_at, now() - interval '1 second')
                   WHERE id = %s AND status = %s""",
                (intent_id, from_status),
            )
    except Exception:
        pass


def _abort_intent_and_delete(intent_id, storage_key: str) -> None:
    """Abort a PENDING intent and delete its object only if this call transitioned it."""
    aborted = False
    try:
        with database.connect(bounded=True) as connection:
            row = connection.execute(
                """UPDATE upload_intents
                   SET status = 'ABORTED'
                   WHERE id = %s AND status = 'PENDING'
                   RETURNING id""",
                (intent_id,),
            ).fetchone()
            aborted = row is not None
    except Exception:
        aborted = False
    if aborted and not storage.delete_object(storage_key):
        _revert_intent_for_cleanup(intent_id, "ABORTED")


def create_presigned_upload(
    user_id,
    *,
    filename: str,
    declared_bytes: int,
    content_type: str | None = None,
    source_ip: str = "unknown",
) -> dict:
    """Validate upload metadata and issue a short-lived S3/R2 presigned PUT URL."""
    _ = content_type  # Always derive MIME server-side from the whitelisted extension.
    settings = get_settings()
    if not settings.presigned_upload_enabled:
        raise AppError("PRESIGNED_UPLOAD_DISABLED", "预签名直传当前已关闭。", status=403)
    cleaned_name = safe_filename(filename)
    ext = Path(cleaned_name).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise InputError("UNSUPPORTED_FORMAT", "不支持的视频格式。", 422)
    if not isinstance(declared_bytes, int) or declared_bytes <= 0:
        raise InputError("INVALID_MEDIA", "上传文件大小无效。", 422)
    if declared_bytes > settings.media_max_bytes:
        raise InputError("FILE_TOO_LARGE", "单个视频不能超过限制大小。", 413)

    resolved_ct = mime_for_filename(cleaned_name)
    storage_key = f"uploads/{user_id}/{uuid4()}{ext}"
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=settings.s3_presign_expires_seconds)
    max_pending_bytes = min(5 * settings.media_max_bytes, MAX_PENDING_UPLOAD_BYTES_CAP)
    limit_keys = [
        ("presign_actor", security.subject_digest(str(user_id)), PRESIGN_ACTOR_LIMIT_PER_MIN),
        ("presign_source", security.subject_digest(source_ip), PRESIGN_SOURCE_LIMIT_PER_MIN),
    ]

    with database.connect(bounded=True) as connection:
        wait = security.enforce_fixed_window_rate(connection, limit_keys, window_seconds=60)
        if wait > 0:
            connection.commit()
            raise RateLimitError("RATE_LIMITED", "请求过于频繁，请稍后重试。", retry_after=wait)
        user_row = connection.execute(
            "SELECT id, role, paid_credits FROM users WHERE id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        if (
            user_row is not None
            and user_row["role"] != "ADMIN"
            and int(user_row.get("paid_credits") or 0) <= 0
            and declared_bytes > settings.trial_max_upload_bytes
        ):
            has_personal_video = connection.execute(
                """SELECT 1 FROM model_providers
                   WHERE owner_user_id = %s AND scope = 'personal' AND category = 'video' AND enabled = true
                   LIMIT 1""",
                (user_id,),
            ).fetchone()
            if has_personal_video is None:
                connection.commit()
                max_mb = max(1, settings.trial_max_upload_bytes // 1_000_000)
                raise InputError(
                    "TRIAL_FILE_TOO_LARGE",
                    f"体验额度单次上传不能超过 {max_mb} MB，请充值积分或使用自带 API Key。",
                    413,
                )
        pending_row = connection.execute(
            """SELECT count(*) AS n, COALESCE(sum(declared_bytes), 0) AS total_bytes
               FROM upload_intents
               WHERE user_id = %s AND status = 'PENDING' AND expires_at > %s""",
            (user_id, now),
        ).fetchone()
        pending_count = int(pending_row["n"])
        pending_bytes = int(pending_row.get("total_bytes") or 0)
        if pending_count >= MAX_PENDING_UPLOAD_INTENTS or pending_bytes + declared_bytes > max_pending_bytes:
            connection.commit()
            raise RateLimitError("TOO_MANY_PENDING_UPLOADS", "待完成的上传任务过多，请稍后重试。", retry_after=60)
        row = connection.execute(
            """INSERT INTO upload_intents (
                   user_id, storage_key, filename, content_type,
                   declared_bytes, max_bytes, status, expires_at
               ) VALUES (%s, %s, %s, %s, %s, %s, 'PENDING', %s)
               RETURNING id, expires_at""",
            (user_id, storage_key, cleaned_name, resolved_ct, declared_bytes, settings.media_max_bytes, expires_at),
        ).fetchone()

    try:
        upload_url = storage.generate_presigned_put_url(
            storage_key,
            content_type=resolved_ct,
            expires_seconds=settings.s3_presign_expires_seconds,
            content_length=declared_bytes,
        )
    except Exception:
        _abort_intent_and_delete(row["id"], storage_key)
        raise

    return {
        "intent_id": str(row["id"]),
        "upload_url": upload_url,
        "method": "PUT",
        "headers": {"Content-Type": resolved_ct},
        "expires_at": row["expires_at"].isoformat(),
    }


def complete_presigned_upload(
    user_id,
    intent_id: UUID,
    *,
    requested_model: str | None = None,
    requested_model_provider_id: str | None = None,
    requested_asr_model: str | None = None,
    requested_asr_provider_id: str | None = None,
    user_role: str = "USER",
    combine_visual: bool = False,
    output_language: str = "zh",
    note_style: str = "detailed",
    extra_prompt: str = "",
) -> dict:
    """Verify uploaded object metadata via HEAD, then atomically charge & enqueue (probing runs in worker)."""
    lang, style, cleaned_extra = validate_note_preferences(output_language, note_style, extra_prompt)
    now = datetime.now(timezone.utc)

    expired_key: str | None = None
    with database.connect(bounded=True) as connection:
        intent = connection.execute(
            "SELECT * FROM upload_intents WHERE id = %s AND user_id = %s FOR UPDATE",
            (intent_id, user_id),
        ).fetchone()
        if intent is None:
            raise NotFoundError("UPLOAD_INTENT_NOT_FOUND", "上传会话不存在。")
        if intent["status"] != "PENDING":
            raise ConflictError("UPLOAD_INTENT_ALREADY_USED", "该上传会话已使用或已失效。")
        if intent["expires_at"] <= now:
            connection.execute(
                "UPDATE upload_intents SET status = 'EXPIRED' WHERE id = %s AND status = 'PENDING'",
                (intent_id,),
            )
            expired_key = intent["storage_key"]
    if expired_key is not None:
        if not storage.delete_object(expired_key):
            _revert_intent_for_cleanup(intent_id, "EXPIRED")
        raise AppError("UPLOAD_INTENT_EXPIRED", "上传链接已过期，请重新上传。", status=410)

    storage_key = intent["storage_key"]
    try:
        meta = storage.object_metadata(storage_key)
    except (ClientError, BotoCoreError) as exc:
        raise AppError("STORAGE_UNAVAILABLE", "对象存储暂不可用，请稍后重试。", status=503) from exc
    if meta is None:
        raise InputError("UPLOAD_NOT_FOUND", "未找到已上传的文件，请重试。", 400)
    actual_size = meta.get("ContentLength")
    max_bytes = int(intent["max_bytes"])
    declared_bytes = int(intent["declared_bytes"])
    if not isinstance(actual_size, int) or actual_size <= 0:
        _abort_intent_and_delete(intent_id, storage_key)
        raise InputError("INVALID_MEDIA", "上传文件大小无效。", 400)
    if actual_size > max_bytes:
        _abort_intent_and_delete(intent_id, storage_key)
        raise InputError("FILE_TOO_LARGE", "上传文件大小超出限制。", 413)
    if actual_size != declared_bytes:
        _abort_intent_and_delete(intent_id, storage_key)
        raise InputError("SIZE_MISMATCH", "上传文件大小与声明不一致。", 400)

    display_name = intent["filename"] or "video"
    effective_combine_visual = bool(combine_visual)
    evidence_mode = FULL_MEDIA if effective_combine_visual else AUDIO_ONLY

    # Single atomic DB transaction: on validation/billing/DB error the transaction rolls back
    # cleanly while leaving the intent PENDING and the S3 object intact for retry.
    settings = get_settings()
    race_expired_key: str | None = None
    with database.connect(bounded=True) as connection:
        user_row = connection.execute(
            "SELECT id, role, paid_credits FROM users WHERE id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        locked_intent = connection.execute(
            "SELECT * FROM upload_intents WHERE id = %s AND user_id = %s FOR UPDATE",
            (intent_id, user_id),
        ).fetchone()
        if locked_intent is None:
            raise NotFoundError("UPLOAD_INTENT_NOT_FOUND", "上传会话不存在。")
        if locked_intent["status"] != "PENDING":
            raise ConflictError("UPLOAD_INTENT_ALREADY_USED", "该上传会话已使用或已失效。")
        if locked_intent["expires_at"] <= datetime.now(timezone.utc):
            connection.execute(
                "UPDATE upload_intents SET status = 'EXPIRED' WHERE id = %s AND status = 'PENDING'",
                (intent_id,),
            )
            race_expired_key = storage_key
        else:
            model, model_pid = model_provider_service.validate_user_model_choice(
                connection, user_id, user_role, "video", requested_model, requested_model_provider_id
            )
            asr_model, asr_pid = model_provider_service.validate_user_model_choice(
                connection,
                user_id,
                user_role,
                "asr",
                requested_asr_model,
                requested_asr_provider_id,
                optional=True,
            )
            uses_global = quota_service.uses_global_provider(connection, model_pid, asr_pid)
            if (
                uses_global
                and user_row is not None
                and user_row["role"] != "ADMIN"
                and int(user_row.get("paid_credits") or 0) <= 0
            ):
                if actual_size > settings.trial_max_upload_bytes:
                    max_mb = max(1, settings.trial_max_upload_bytes // 1_000_000)
                    raise InputError(
                        "TRIAL_FILE_TOO_LARGE",
                        f"体验额度单次上传不能超过 {max_mb} MB，请充值积分或使用自带 API Key。",
                        413,
                    )
                _enforce_trial_recent_fail_limit(connection, user_id)
            row = connection.execute(
                """INSERT INTO tasks (
                       user_id, source_type, combine_visual, display_filename, duration_seconds,
                       requested_model, requested_model_provider_id,
                       requested_asr_model, requested_asr_provider_id, evidence_mode,
                       output_language, note_style, extra_prompt, status, stage, submitted_at
                   ) VALUES (%s, 'LOCAL', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'QUEUED', 'QUEUED', clock_timestamp())
                   RETURNING id, status, stage, combine_visual, requested_model, requested_model_provider_id,
                             requested_asr_model, requested_asr_provider_id, output_language, note_style""",
                (
                    user_id,
                    effective_combine_visual,
                    display_name,
                    None,
                    model,
                    model_pid,
                    asr_model,
                    asr_pid,
                    evidence_mode,
                    lang,
                    style,
                    cleaned_extra,
                ),
            ).fetchone()
            billing_bucket, billing_amount = quota_service.charge_for_task_enqueue(
                connection,
                user_id,
                row["id"],
                uses_global=uses_global,
                duration_seconds=None,
                retry_count=0,
            )
            connection.execute(
                "UPDATE upload_intents SET status = 'COMPLETED' WHERE id = %s",
                (intent_id,),
            )
            if billing_bucket != "NONE":
                connection.execute(
                    "UPDATE tasks SET billing_bucket=%s, billing_amount=%s WHERE id=%s",
                    (billing_bucket, billing_amount, row["id"]),
                )
            connection.execute(
                """INSERT INTO media_assets (task_id, user_id, asset_kind, storage_key, byte_size, has_audio)
                   VALUES (%s, %s, 'ORIGINAL', %s, %s, %s)""",
                (row["id"], user_id, storage_key, actual_size, None),
            )

    if race_expired_key is not None:
        if not storage.delete_object(race_expired_key):
            _revert_intent_for_cleanup(intent_id, "EXPIRED")
        raise AppError("UPLOAD_INTENT_EXPIRED", "上传链接已过期，请重新上传。", status=410)

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "stage": row["stage"],
        "source_type": "LOCAL",
        "filename": display_name,
        "duration_seconds": None,
        "has_audio": None,
        "combine_visual": bool(row["combine_visual"]),
        "requested_model": row["requested_model"],
        "requested_model_provider_id": str(row["requested_model_provider_id"]) if row.get("requested_model_provider_id") else None,
        "requested_asr_model": row["requested_asr_model"],
        "requested_asr_provider_id": str(row["requested_asr_provider_id"]) if row.get("requested_asr_provider_id") else None,
        "output_language": row["output_language"],
        "note_style": row["note_style"],
        "billing_bucket": billing_bucket,
        "billing_amount": billing_amount,
    }
