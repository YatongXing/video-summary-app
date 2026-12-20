"""Ingestion service: fast local upload (ffprobe + S3) and instant async URL enqueue."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.ai.asr.base import validate_asr_choice
from app.ai.models.registry import validate_choice
from app.ai.prompts import validate_note_preferences
from app.core import database, storage
from app.core.errors import InputError
from app.media.formats import mime_for_filename
from app.media.probe import probe_media
from app.sources.base import AUDIO_ONLY, FULL_MEDIA
from app.sources.registry import resolve_url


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
    requested_asr_model: str | None = None,
    output_language: str = "zh",
    note_style: str = "detailed",
    extra_prompt: str = "",
) -> dict:
    """Fast ffprobe validation -> S3 upload -> DB task & asset registration."""
    model = validate_choice(requested_model)
    asr_model = validate_asr_choice(requested_asr_model)
    lang, style, cleaned_extra = validate_note_preferences(output_language, note_style, extra_prompt)
    info = probe_media(temp_path, filename=filename)
    display_name = filename or f"imported-video.{info.container}"
    object_key = f"originals/{user_id}/{uuid4()}"

    storage.upload_file(temp_path, object_key, content_type=mime_for_filename(display_name))
    try:
        with database.connect(bounded=True) as connection:
            row = connection.execute(
                """INSERT INTO tasks (
                       user_id, source_type, display_filename, duration_seconds,
                       requested_model, requested_asr_model, evidence_mode,
                       output_language, note_style, extra_prompt, status, stage, submitted_at
                   ) VALUES (%s, 'LOCAL', %s, %s, %s, %s, %s, %s, %s, %s, 'QUEUED', 'QUEUED', clock_timestamp())
                   RETURNING id, status, stage, requested_model, requested_asr_model, output_language, note_style""",
                (user_id, display_name, info.duration_seconds, model, asr_model, FULL_MEDIA, lang, style, cleaned_extra),
            ).fetchone()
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
        "requested_model": row["requested_model"],
        "requested_asr_model": row["requested_asr_model"],
        "output_language": row["output_language"],
        "note_style": row["note_style"],
    }


def submit_url_task(
    user_id,
    url: str,
    *,
    combine_visual: bool = False,
    requested_model: str | None = None,
    requested_asr_model: str | None = None,
    output_language: str = "zh",
    note_style: str = "detailed",
    extra_prompt: str = "",
) -> dict:
    """Validate URL via pluggable SourceProvider registry and immediately enqueue an async task."""
    provider, parsed = resolve_url(url)
    model = validate_choice(requested_model)
    asr_model = validate_asr_choice(requested_asr_model)
    lang, style, cleaned_extra = validate_note_preferences(output_language, note_style, extra_prompt)
    initial_evidence = FULL_MEDIA if combine_visual else AUDIO_ONLY

    with database.connect(bounded=True) as connection:
        row = connection.execute(
            """INSERT INTO tasks (
                   user_id, source_type, source_platform, source_url, source_meta,
                   combine_visual, display_filename, requested_model, requested_asr_model,
                   evidence_mode, output_language, note_style, extra_prompt, status, stage, submitted_at
               ) VALUES (%s, 'URL', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'QUEUED', 'QUEUED', clock_timestamp())
               RETURNING id, status, stage, requested_model, requested_asr_model, output_language, note_style""",
            (
                user_id,
                provider.platform,
                parsed.canonical_url,
                Jsonb(parsed.meta),
                bool(combine_visual),
                parsed.display_name,
                model,
                asr_model,
                initial_evidence,
                lang,
                style,
                cleaned_extra,
            ),
        ).fetchone()

    return {
        "id": str(row["id"]),
        "status": row["status"],
        "stage": row["stage"],
        "source_type": "URL",
        "source_platform": provider.platform,
        "filename": parsed.display_name,
        "combine_visual": bool(combine_visual),
        "requested_model": row["requested_model"],
        "requested_asr_model": row["requested_asr_model"],
        "output_language": row["output_language"],
        "note_style": row["note_style"],
    }
