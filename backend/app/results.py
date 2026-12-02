"""Validated private bilingual results and owner-only Markdown downloads."""

import json
import re
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
import psycopg
from psycopg.types.json import Jsonb

from app import database, maintenance, object_store, tasks
from app.auth import Principal, current_user
from app.bilibili_evidence import FULL, LABELS, segments
from app.content_auth import authorize_owner
from app.control_plane import JournalError
from app.queue import assert_fence
from app.result_contract import (
    OutputError,
    markdown_escape as _markdown_text,
    parse_json_candidate as _parse,
    render_legacy_markdown,
    render_markdown,
    render_note_markdown,
    validate_export,
    validate_note_export,
    validate_output,
)

router = APIRouter()


def _normalize_subtitles(subtitles, duration):
    if not subtitles:
        return None
    rows = [
        [item.start_seconds, item.end_seconds, item.text]
        if hasattr(item, "start_seconds")
        else list(item)
        for item in subtitles
    ]
    try:
        return segments(rows, float(duration), require_coverage=False)
    except (ValueError, TypeError):
        return None


def _serialize_subtitles(raw_subtitles, duration):
    cues = _normalize_subtitles(raw_subtitles, duration)
    if not cues:
        return []
    return [
        {"start_seconds": float(start), "end_seconds": float(end), "text": text}
        for start, end, text in cues
    ]


def _validate_publish_candidates(candidates, filename, duration):
    if not isinstance(candidates, dict) or not candidates or not set(candidates) <= {"zh", "en"}:
        raise OutputError()
    is_v2 = any(isinstance(item, dict) and "markdown" in item for item in candidates.values())
    if is_v2:
        if len(candidates) != 1:
            raise OutputError()
        validated = {}
        for language, candidate in candidates.items():
            if not isinstance(candidate, dict) or set(candidate) != {"language", "note_style", "markdown"}:
                raise OutputError()
            if candidate["language"] != language:
                raise OutputError("language")
            doc = validate_note_export(
                {
                    "schema_version": "2.0",
                    "video": {"filename": filename, "duration_seconds": float(duration)},
                    "language": language,
                    "note_style": candidate["note_style"],
                    "markdown": candidate["markdown"],
                }
            )
            validated[language] = {
                "export": doc,
                "presentation": {"format": "markdown", "note_style": doc["note_style"]},
            }
        return validated
    if set(candidates) != {"zh", "en"}:
        raise OutputError()
    return {
        language: validate_output(candidate, filename, duration, language)
        for language, candidate in candidates.items()
    }


def publish(task_id, generation, owner, candidates, synthetic=False, subtitles=()):
    """The validated bodies, asset ledger and successful state commit together."""
    maintenance.ensure_open()
    if not isinstance(candidates, dict) or not candidates or not set(candidates) <= {"zh", "en"}:
        raise OutputError()
    with tasks.connect() as connection:
        user, task = tasks.lock_user_and_task(connection, task_id)
        assert_fence(task, user, generation, owner, tasks.utcnow())
        normalized_subtitles = _normalize_subtitles(subtitles, task["duration_seconds"])
        results = _validate_publish_candidates(candidates, task["display_filename"], task["duration_seconds"])
        connection.execute(
            "UPDATE tasks SET subtitles=%s WHERE id=%s AND user_id=%s",
            (Jsonb(normalized_subtitles) if normalized_subtitles else None, task_id, user["id"]),
        )
        for language, result in results.items():
            identifier = uuid4()
            connection.execute(
                """INSERT INTO task_results(id,task_id,user_id,language,lease_generation,export_document,presentation,synthetic)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    identifier,
                    task_id,
                    user["id"],
                    language,
                    generation,
                    Jsonb(result["export"]),
                    Jsonb(result["presentation"]),
                    bool(synthetic),
                ),
            )
            for kind, suffix in (("RESULT_JSON", "export"), ("RESULT_DOCUMENT", "presentation")):
                body = result["export"] if suffix == "export" else result["presentation"]
                connection.execute(
                    """INSERT INTO media_assets(task_id,user_id,asset_kind,storage_key,byte_size)
                    VALUES(%s,%s,%s,%s,%s)""",
                    (
                        task_id,
                        user["id"],
                        kind,
                        f"db-result/{identifier}/{suffix}",
                        len(json.dumps(body, ensure_ascii=False, allow_nan=False).encode()),
                    ),
                )
        now = tasks.utcnow()
        assert_fence(task, user, generation, owner, now)
        maintenance.ensure_open()
        result = tasks.finish_locked_attempt(connection, user, task, now)
        maintenance.ensure_open()
        return result


def _active_content(connection, task_id, user, purpose=None, scope="summary", request_id=None, audit=False):
    if purpose is not None or request_id is not None:
        raise HTTPException(410, "Support authorization retired")
    return authorize_owner(connection, user, task_id)


def get_result(task_id, user, language=None, purpose=None, *, request_id=None, display_only=False):
    with tasks.connect() as connection:
        task = _active_content(connection, task_id, user, purpose, "summary", request_id=request_id)
        if task["status"] != "SUCCEEDED":
            raise HTTPException(409, "Result is not ready")
        rows = connection.execute(
            "SELECT * FROM task_results WHERE task_id=%s AND user_id=%s "
            "ORDER BY CASE WHEN language='zh' THEN 0 ELSE 1 END, created_at ASC",
            (task_id, task["user_id"]),
        ).fetchall()
        if not rows:
            raise HTTPException(409, "Result is not ready")

        v2_rows = [
            r for r in rows
            if isinstance(r.get("export_document"), dict) and r["export_document"].get("schema_version") == "2.0"
        ]
        if v2_rows:
            row = v2_rows[0]
            if language is not None and row["language"] != language:
                raise HTTPException(409, "Result is not ready")
            try:
                doc = validate_note_export(row["export_document"])
                if doc["language"] != row["language"]:
                    raise OutputError()
                pres = row.get("presentation")
                if not isinstance(pres, dict) or pres.get("format") != "markdown" or pres.get("note_style") != doc["note_style"]:
                    raise OutputError()
            except (OutputError, TypeError, KeyError, ValueError):
                raise HTTPException(409, "Stored result failed validation") from None
            _active_content(connection, task_id, user, purpose, "summary", request_id=request_id)
            subtitle_items = _serialize_subtitles(
                task.get("subtitles") or task.get("bilibili_transcript"),
                task["duration_seconds"],
            )
            row_lang = doc["language"]
            evidence = LABELS[task.get("bilibili_evidence", FULL)][row_lang] if task["input_kind"] == "BILIBILI" else None
            payload = {
                "format": "markdown",
                "language": row_lang,
                "note_style": doc["note_style"],
                "markdown": doc["markdown"],
                "subtitles": subtitle_items,
            }
            if evidence is not None:
                payload["evidence"] = evidence
            if not display_only:
                payload.update(
                    {
                        "schema_version": "2.0",
                        "filename": doc["video"]["filename"],
                        "duration_seconds": doc["video"]["duration_seconds"],
                        "offline_test": row["synthetic"],
                    }
                )
            return payload

        # Legacy 1.0 fallback: read-only plain text summary (zh preferred), no chapters or bilingual toggle.
        row = next((r for r in rows if language is not None and r["language"] == language), None) if language is not None else rows[0]
        if row is None:
            raise HTTPException(409, "Result is not ready")
        row_lang = row["language"]
        try:
            validate_export(row["export_document"])
            if row["export_document"]["language"] != row_lang:
                raise OutputError()
            candidate = dict(
                row["presentation"],
                language=row_lang,
                summary=row["export_document"]["summary"],
                key_events=row["export_document"]["key_events"],
            )
            validated = validate_output(candidate, task["display_filename"], task["duration_seconds"], row_lang)
            if validated["export"] != row["export_document"]:
                raise OutputError()
        except (OutputError, TypeError, KeyError, ValueError):
            raise HTTPException(409, "Stored result failed validation") from None
        _active_content(connection, task_id, user, purpose, "summary", request_id=request_id)
        subtitle_items = _serialize_subtitles(
            task.get("subtitles") or task.get("bilibili_transcript"),
            task["duration_seconds"],
        )
        evidence = LABELS[task.get("bilibili_evidence", FULL)][row_lang] if task["input_kind"] == "BILIBILI" else None
        payload = {
            "format": "legacy_plain",
            "language": row_lang,
            "summary": validated["export"]["summary"],
            "subtitles": subtitle_items,
        }
        if evidence is not None:
            payload["evidence"] = evidence
        if not display_only:
            payload.update(
                {
                    "schema_version": "1.0",
                    "offline_test": row["synthetic"],
                }
            )
        return payload


@router.get("/tasks/{task_id}/result")
def result_route(task_id: UUID, language: str | None = Query(None, pattern="^(zh|en)$"), user: Principal = Depends(current_user)):
    return get_result(task_id, user, language, display_only=True)


@router.get("/tasks/{task_id}/export")
def export_route(task_id: UUID, language: str | None = Query(None, pattern="^(zh|en)$"), user: Principal = Depends(current_user)):
    result = get_result(task_id, user, language, display_only=False)
    out_lang = result["language"]
    if result.get("format") == "markdown":
        content = render_note_markdown(result)
        filename = f"video-note-{out_lang}.md"
    else:
        content = render_legacy_markdown(result, out_lang)
        filename = f"video-summary-{out_lang}.md"
    return Response(
        content,
        media_type="text/markdown",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


def _video_response(task_id: UUID, request: Request, user: Principal = Depends(current_user), *, purpose=None, request_id=None):
    with tasks.connect() as connection:
        task = _active_content(connection, task_id, user, purpose, "video", request_id=request_id)
        if task["input_kind"] != "LOCAL":
            raise HTTPException(404, "Video not found")
        asset = connection.execute(
            "SELECT storage_key,byte_size FROM media_assets WHERE task_id=%s AND user_id=%s AND asset_kind='ORIGINAL' AND cleanup_state='REGISTERED' ORDER BY created_at,id LIMIT 1",
            (task_id, task["user_id"]),
        ).fetchone()
        if asset is None:
            raise HTTPException(404, "Video not found")
    client = object_store.client()
    try:
        metadata = client.head_object(Bucket=object_store.bucket(), Key=asset["storage_key"])
        length = metadata["ContentLength"]
    except Exception:
        raise HTTPException(503, "Video temporarily unavailable") from None
    with tasks.connect() as connection:
        _active_content(connection, task_id, user, purpose, "video", request_id=request_id)
    start, end = 0, length - 1
    partial = False
    header = request.headers.get("range")
    if header:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", header)
        if not match or not any(match.groups()) or any(len(part) > 20 for part in match.groups()):
            raise HTTPException(416, "Invalid range", headers={"Content-Range": f"bytes */{length}"})
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), length - 1) if last else length - 1
        else:
            start = max(0, length - int(last))
        if start >= length or start > end:
            raise HTTPException(416, "Invalid range", headers={"Content-Range": f"bytes */{length}"})
        partial = True
    try:
        stream = client.get_object(Bucket=object_store.bucket(), Key=asset["storage_key"], Range=f"bytes={start}-{end}")["Body"]
    except Exception:
        raise HTTPException(503, "Video temporarily unavailable") from None
    with tasks.connect() as connection:
        try:
            _active_content(connection, task_id, user, purpose, "video", request_id=request_id)
        except BaseException:
            stream.close()
            raise

    def content():
        try:
            # Reuse a single autocommit connection so each chunk sees live committed state without reconnect churn.
            with database.connect(bounded=True, autocommit=True) as connection:
                remaining = end - start + 1
                while remaining:
                    _active_content(connection, task_id, user, purpose, "video", request_id=request_id)
                    chunk = stream.read(min(256 * 1024, remaining))
                    if not chunk:
                        return
                    # A revoke/delete during an object read must stop that continuation.
                    _active_content(connection, task_id, user, purpose, "video", request_id=request_id)
                    remaining -= len(chunk)
                    yield chunk
        except (HTTPException, psycopg.Error, JournalError):
            return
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
        media_type="video/quicktime" if (task["display_filename"] or "").lower().endswith(".mov") else "video/mp4",
        headers=headers,
    )


@router.get("/tasks/{task_id}/video")
def video_route(task_id: UUID, request: Request, user: Principal = Depends(current_user)):
    return _video_response(task_id, request, user)
