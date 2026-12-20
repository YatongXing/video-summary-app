"""Result publishing, Markdown export, and owner-only video streaming service."""

from __future__ import annotations

import re
from uuid import UUID

from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from psycopg.types.json import Jsonb

from app.ai.result_contract import OutputError, render_note_markdown, validate_note_export
from app.core import database, storage
from app.core.errors import AppError, ConflictError, NotFoundError
from app.media.formats import mime_for_filename
from app.media.subtitles import normalize_segments
from app.services import quota_service, task_service
from app.sources.base import EVIDENCE_LABELS, FULL_MEDIA


def _normalize_subtitles(subtitles, duration: float | None):
    if not subtitles or duration is None:
        return None
    rows = [
        [item.start_seconds, item.end_seconds, item.text]
        if hasattr(item, "start_seconds")
        else list(item)
        for item in subtitles
    ]
    try:
        return normalize_segments(rows, float(duration), require_coverage=False)
    except (ValueError, TypeError):
        return None


def _serialize_subtitles(raw_subtitles, duration: float | None) -> list[dict]:
    cues = _normalize_subtitles(raw_subtitles, duration)
    if not cues:
        return []
    return [
        {"start_seconds": float(start), "end_seconds": float(end), "text": text}
        for start, end, text in cues
    ]


def publish(
    task_id,
    generation: int,
    owner: str,
    candidate: dict,
    *,
    synthetic: bool = False,
    subtitles=(),
) -> dict:
    """Validate and atomically commit Markdown note result and SUCCEEDED task state."""
    if not isinstance(candidate, dict) or set(candidate) != {"language", "note_style", "markdown"}:
        raise OutputError()
    with database.connect(bounded=True) as connection:
        user, task = task_service.lock_user_and_task(connection, task_id)
        now = quota_service.utcnow()
        task_service.assert_lease_fence(task, user, generation, owner, now)
        duration = float(task["duration_seconds"])
        filename = task["display_filename"] or "video"
        doc = validate_note_export({
            "schema_version": "2.0",
            "video": {"filename": filename, "duration_seconds": duration},
            "language": candidate["language"],
            "note_style": candidate["note_style"],
            "markdown": candidate["markdown"],
        })
        normalized_subs = _normalize_subtitles(subtitles, duration)
        if normalized_subs:
            connection.execute(
                "UPDATE tasks SET subtitles=%s WHERE id=%s AND user_id=%s",
                (Jsonb(normalized_subs), task_id, user["id"]),
            )
        connection.execute(
            """INSERT INTO task_results (
                   task_id, user_id, language, lease_generation, note_style, markdown, export_document, synthetic
               ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (task_id, language) DO UPDATE
               SET lease_generation = EXCLUDED.lease_generation,
                   note_style = EXCLUDED.note_style,
                   markdown = EXCLUDED.markdown,
                   export_document = EXCLUDED.export_document,
                   synthetic = EXCLUDED.synthetic,
                   created_at = now()""",
            (
                task_id,
                user["id"],
                doc["language"],
                generation,
                doc["note_style"],
                doc["markdown"],
                Jsonb(doc),
                bool(synthetic),
            ),
        )
        return task_service.finish_locked_attempt(connection, user, task, quota_service.utcnow())


def _authorize_owner(connection, user_id: UUID, task_id: UUID) -> dict:
    user = connection.execute("SELECT id, disabled_at FROM users WHERE id=%s", (user_id,)).fetchone()
    if user is None or user["disabled_at"] is not None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在。")
    task = connection.execute(
        "SELECT * FROM tasks WHERE id=%s AND user_id=%s AND deletion_requested_at IS NULL AND deleted_at IS NULL",
        (task_id, user_id),
    ).fetchone()
    if task is None:
        raise NotFoundError("TASK_NOT_FOUND", "任务不存在。")
    return task


def get_result(task_id: UUID, user_id: UUID, language: str | None = None, *, display_only: bool = False) -> dict:
    with database.connect(bounded=True) as connection:
        task = _authorize_owner(connection, user_id, task_id)
        if task["status"] != "SUCCEEDED":
            raise ConflictError("RESULT_NOT_READY", "Result is not ready")
        if language:
            row = connection.execute(
                "SELECT * FROM task_results WHERE task_id=%s AND user_id=%s AND language=%s",
                (task_id, user_id, language),
            ).fetchone()
        else:
            row = connection.execute(
                "SELECT * FROM task_results WHERE task_id=%s AND user_id=%s ORDER BY created_at DESC LIMIT 1",
                (task_id, user_id),
            ).fetchone()
        if row is None:
            raise ConflictError("RESULT_NOT_READY", "Result is not ready")
        doc = validate_note_export(row["export_document"])
        lang = doc["language"]
        subs = _serialize_subtitles(task.get("subtitles") or task.get("transcript"), task["duration_seconds"])
        evidence = None
        if task["source_type"] == "URL":
            evidence = EVIDENCE_LABELS.get(task.get("evidence_mode") or FULL_MEDIA, EVIDENCE_LABELS[FULL_MEDIA])[lang]
        payload = {
            "format": "markdown",
            "language": lang,
            "note_style": doc["note_style"],
            "markdown": doc["markdown"],
            "subtitles": subs,
        }
        if evidence is not None:
            payload["evidence"] = evidence
        if not display_only:
            payload.update({
                "schema_version": "2.0",
                "filename": doc["video"]["filename"],
                "duration_seconds": doc["video"]["duration_seconds"],
                "offline_test": bool(row["synthetic"]),
            })
        return payload


def export_markdown(task_id: UUID, user_id: UUID, language: str | None = None) -> Response:
    result = get_result(task_id, user_id, language, display_only=False)
    out_lang = result["language"]
    content = render_note_markdown(result)
    filename = f"video-note-{out_lang}.md"
    return Response(
        content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


def stream_video(task_id: UUID, user_id: UUID, request: Request) -> StreamingResponse:
    with database.connect(bounded=True) as connection:
        task = _authorize_owner(connection, user_id, task_id)
        if task["source_type"] != "LOCAL":
            raise NotFoundError("VIDEO_NOT_FOUND", "Video not found")
        asset = connection.execute(
            "SELECT storage_key, byte_size FROM media_assets "
            "WHERE task_id=%s AND user_id=%s AND asset_kind='ORIGINAL' AND cleanup_state='REGISTERED' "
            "ORDER BY created_at, id LIMIT 1",
            (task_id, user_id),
        ).fetchone()
        if asset is None:
            raise NotFoundError("VIDEO_NOT_FOUND", "Video not found")
    try:
        metadata = storage.head_object(asset["storage_key"])
        length = int(metadata["ContentLength"])
    except Exception:
        raise AppError("VIDEO_UNAVAILABLE", "Video temporarily unavailable", status=503) from None

    start, end = 0, length - 1
    partial = False
    header = request.headers.get("range")
    if header:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
        if not match or not any(match.groups()):
            raise AppError("INVALID_RANGE", "Invalid range", status=416, headers={"Content-Range": f"bytes */{length}"})
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), length - 1) if last else length - 1
        else:
            start = max(0, length - int(last))
        if start >= length or start > end:
            raise AppError("INVALID_RANGE", "Invalid range", status=416, headers={"Content-Range": f"bytes */{length}"})
        partial = True

    try:
        stream = storage.get_object_range(asset["storage_key"], start, end)
    except Exception:
        raise AppError("VIDEO_UNAVAILABLE", "Video temporarily unavailable", status=503) from None

    def content():
        try:
            remaining = end - start + 1
            while remaining > 0:
                chunk = stream.read(min(256 * 1024, remaining))
                if not chunk:
                    return
                remaining -= len(chunk)
                yield chunk
        finally:
            stream.close()

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start + 1),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }
    if partial:
        headers["Content-Range"] = f"bytes {start}-{end}/{length}"
    return StreamingResponse(
        content(),
        status_code=206 if partial else 200,
        media_type=mime_for_filename(task["display_filename"]),
        headers=headers,
    )
