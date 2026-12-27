"""Unified, parallelized task execution pipeline (local + async URL sources)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
import tempfile
import time

from psycopg.types.json import Jsonb

from app.ai.asr.base import ASR_SECONDS
from app.ai.contracts import (
    AdapterError,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    TranscriptSegment,
    VisualEvidence,
    validate_response,
    validate_usage,
)
from app.ai.http_transport import valid_identifier
from app.ai.result_contract import OutputError
from app.ai.visual_batch import summarize_visual
from app.core import storage
from app.core.config import get_settings
from app.core.errors import InputError
from app.media.exec import PreprocessError
from app.media.pipeline import PreparedAudio, prepare_audio_only, prepare_media
from app.media.probe import probe_media
from app.media.subtitles import extract_embedded_subtitles, normalize_segments
from app.services import provider_factory, quota_service, result_service
from app.sources.base import AUDIO_ONLY, FULL_MEDIA, PLATFORM_SUBTITLES, ParsedSource, SourceError
from app.sources.registry import get_provider

logger = logging.getLogger(__name__)


class ProcessingCancelled(Exception):
    pass


class AlreadyAnalyzed(AdapterError):
    def __init__(self):
        super().__init__("internal")


def _check(context) -> bool:
    if context.cancelled.is_set() or context.checkpoint() is False:
        raise ProcessingCancelled("Processing cancelled")
    return True


def _deadline_checkpoint(context, deadline: float):
    def check() -> bool:
        _check(context)
        if time.monotonic() > deadline:
            raise AdapterError("timeout")
        return True

    return check


def _record_phase(context, phase: str, job_id: str | None = None) -> None:
    def write(conn, task):
        conn.execute(
            "UPDATE model_calls SET execution_phase=%s, asr_provider_task_id=COALESCE(%s, asr_provider_task_id) "
            "WHERE task_id=%s AND lease_generation=%s",
            (phase, job_id, task["id"], context.generation),
        )

    context.fenced_write(write)


def _record_finish(context, status: str, response: ModelResponse | None = None, error: AdapterError | None = None) -> None:
    usage = response.usage if response is not None else error.usage if error is not None else TokenUsage()
    request_id = response.request_id if response is not None else error.request_id if error is not None else None
    try:
        validate_usage(usage)
        if request_id is not None:
            request_id = request_id.strip()[:128] or None
    except AdapterError:
        usage = TokenUsage()
        request_id = None
    reason = getattr(error, "diagnostic_reason", None) if error is not None else None

    def write(conn, task):
        conn.execute(
            """UPDATE model_calls
               SET status=%s, request_id=%s, input_tokens=%s, output_tokens=%s, cached_tokens=%s,
                   model_version=COALESCE(%s, model_version), error_category=%s,
                   diagnostic_reason=%s, finished_at=now()
               WHERE task_id=%s AND lease_generation=%s""",
            (
                status,
                request_id,
                usage.input_tokens,
                usage.output_tokens,
                usage.cached_tokens,
                response.model_version if response else None,
                error.failure_category if error else None,
                reason,
                task["id"],
                context.generation,
            ),
        )

    context.fenced_write(write)


def _load_attempt_context(context) -> tuple[dict, dict | None]:
    def load(conn, task):
        if conn.execute(
            "SELECT id FROM model_calls WHERE task_id=%s AND lease_generation=%s",
            (task["id"], context.generation),
        ).fetchone():
            raise AlreadyAnalyzed()
        original = conn.execute(
            """SELECT storage_key, has_audio FROM media_assets
               WHERE task_id=%s AND user_id=%s AND asset_kind='ORIGINAL' AND cleanup_state='REGISTERED'
               ORDER BY created_at, id LIMIT 1""",
            (task["id"], task["user_id"]),
        ).fetchone()
        return task, original

    return context.fenced_write(load)


def _to_transcript_segments(raw_cues) -> tuple[TranscriptSegment, ...]:
    if not raw_cues:
        return ()
    return tuple(TranscriptSegment(float(s), float(e), str(t)) for s, e, t in raw_cues)


def _ensure_model_call(context, adapter) -> None:
    model_ver = valid_identifier(adapter.model_version)

    def write(conn, current_task):
        attempt = conn.execute(
            "SELECT id FROM task_attempts WHERE task_id=%s AND lease_generation=%s",
            (current_task["id"], context.generation),
        ).fetchone()
        conn.execute(
            """INSERT INTO model_calls (
                   task_id, user_id, attempt_id, lease_generation, status, model_version
               ) VALUES (%s, %s, %s, %s, 'RUNNING', %s)
               ON CONFLICT (task_id, lease_generation) DO NOTHING""",
            (current_task["id"], current_task["user_id"], attempt["id"], context.generation, model_ver),
        )

    context.fenced_write(write)


def _run_asr(context, adapter, audio: PreparedAudio, duration: float, task: dict) -> tuple[TranscriptSegment, ...]:
    _ensure_model_call(context, adapter)
    asr = provider_factory.build_task_asr_adapter(task)
    url = asr.upload_audio(audio.path, lambda: _check(context))
    check = _deadline_checkpoint(context, time.monotonic() + ASR_SECONDS)
    transcribed = asr.transcribe(url, audio, duration, check, lambda p, j=None: _record_phase(context, p, j))
    if not transcribed:
        return ()
    cues = normalize_segments([[s.start_seconds, s.end_seconds, s.text] for s in transcribed], duration)
    context.fenced_write(
        lambda conn, t: conn.execute(
            "UPDATE tasks SET transcript=%s WHERE id=%s AND user_id=%s",
            (Jsonb(cues), t["id"], t["user_id"]),
        )
    )
    return _to_transcript_segments(cues)


def _load_visual_frames(prepared) -> tuple[VisualEvidence, ...]:
    return tuple(
        VisualEvidence(
            timestamp_seconds=f.timestamp_seconds,
            data=f.path.read_bytes(),
            track_index=f.track_index,
            sampled_seconds=f.sampled_seconds,
        )
        for f in prepared.frames
    )


def _prepare_evidence(context, adapter, task: dict, original_asset: dict | None, work_dir: Path):
    settings = get_settings()
    output_language = task.get("output_language") or "zh"
    note_style = task.get("note_style") or "detailed"
    extra_prompt = task.get("extra_prompt") or ""
    timeout = float(settings.summary_timeout_seconds)

    source_type = task["source_type"]
    media_path: Path | None = None
    media_info = None
    duration = float(task["duration_seconds"]) if task.get("duration_seconds") is not None else None
    evidence_mode = task.get("evidence_mode") or FULL_MEDIA
    cached_transcript = task.get("transcript")
    has_audio = bool(original_asset and original_asset.get("has_audio"))

    if source_type == "URL":
        context.set_stage("DOWNLOADING")
        provider = get_provider(task.get("source_platform") or "")
        if provider is None:
            raise SourceError("UNSUPPORTED_PLATFORM", "远程平台不受支持。", 422)
        parsed = ParsedSource(
            platform=provider.platform,
            canonical_url=task["source_url"],
            display_name=task.get("display_filename") or provider.display_name,
            meta=dict(task.get("source_meta") or {}),
        )
        trial_limit = float(settings.trial_max_duration_seconds) if task.get("billing_bucket") == "TRIAL" else None
        try:
            fetched = provider.fetch(
                parsed,
                work_dir,
                combine_visual=bool(task.get("combine_visual")),
                checkpoint=lambda: _check(context),
                max_duration_seconds=trial_limit,
            )
        except SourceError as exc:
            if exc.code == "TRIAL_DURATION_EXCEEDED" and task.get("billing_bucket") == "TRIAL":
                upgraded = bool(context.fenced_write(lambda conn, t: quota_service.upgrade_trial_task_to_paid(conn, t)))
                if upgraded:
                    task["billing_bucket"] = "PAID"
                    fetched = provider.fetch(
                        parsed,
                        work_dir,
                        combine_visual=bool(task.get("combine_visual")),
                        checkpoint=lambda: _check(context),
                        max_duration_seconds=None,
                    )
                else:
                    raise
            else:
                raise
        duration = fetched.duration_seconds
        evidence_mode = fetched.evidence_mode
        media_path = fetched.media_path
        has_audio = fetched.has_audio
        if fetched.transcript:
            cached_transcript = fetched.transcript
        context.fenced_write(
            lambda conn, t: conn.execute(
                """UPDATE tasks
                   SET duration_seconds=%s, display_filename=%s, evidence_mode=%s, transcript=COALESCE(%s, transcript)
                   WHERE id=%s""",
                (
                    duration,
                    fetched.display_filename,
                    evidence_mode,
                    Jsonb(fetched.transcript) if fetched.transcript else None,
                    t["id"],
                ),
            )
        )
    else:
        if original_asset is None:
            raise AdapterError("internal")
        media_path = work_dir / "original"
        storage.download_file(
            original_asset["storage_key"],
            media_path,
            max_bytes=settings.media_max_bytes,
            checkpoint=lambda: _check(context),
        )
        media_info = probe_media(media_path, filename=task.get("display_filename"))
        duration = media_info.duration_seconds
        has_audio = media_info.has_audio
        effective_combine_visual = bool(task.get("combine_visual")) or not has_audio
        if not has_audio and evidence_mode != FULL_MEDIA:
            evidence_mode = FULL_MEDIA

        def _persist_local_probe(conn, t):
            conn.execute(
                "UPDATE tasks SET duration_seconds=%s, combine_visual=%s, evidence_mode=%s WHERE id=%s",
                (duration, effective_combine_visual, evidence_mode, t["id"]),
            )
            conn.execute(
                "UPDATE media_assets SET has_audio=%s WHERE task_id=%s AND storage_key=%s",
                (has_audio, t["id"], original_asset["storage_key"]),
            )

        context.fenced_write(_persist_local_probe)

    if duration is None or duration <= 0:
        raise AdapterError("input")

    if (
        task.get("billing_bucket") == "TRIAL"
        and duration > settings.trial_max_duration_seconds
    ):
        upgraded = bool(context.fenced_write(lambda conn, t: quota_service.upgrade_trial_task_to_paid(conn, t)))
        if upgraded:
            task["billing_bucket"] = "PAID"
        else:
            minutes = max(1, settings.trial_max_duration_seconds // 60)
            raise SourceError(
                "TRIAL_DURATION_EXCEEDED",
                f"体验额度仅支持 {minutes} 分钟以内的视频，请使用自带 API Key 或充值积分。",
                422,
            )

    context.set_stage("PREPARING")
    transcript_segs = _to_transcript_segments(cached_transcript)
    frames: tuple[VisualEvidence, ...] = ()
    limitations: tuple[str, ...] = ()

    # Try embedded subtitles for local uploads before paying for ASR.
    if source_type == "LOCAL" and not transcript_segs and media_path is not None:
        raw_subs = extract_embedded_subtitles(media_path, duration, checkpoint=lambda: _check(context))
        if raw_subs:
            transcript_segs = _to_transcript_segments(raw_subs)

    if evidence_mode == PLATFORM_SUBTITLES:
        if not transcript_segs:
            raise AdapterError("no_speech")
        limitations = ("Use only the supplied platform subtitles. Visuals were not analyzed.",)

    elif evidence_mode == AUDIO_ONLY:
        if not transcript_segs and media_path is not None:
            context.set_stage("TRANSCRIBING")
            audio, silent, _ = prepare_audio_only(
                media_path,
                work_dir,
                media_info=media_info,
                checkpoint=lambda: _check(context),
            )
            if not silent and audio is not None:
                transcript_segs = _run_asr(context, adapter, audio, duration, task)
            if not transcript_segs:
                # For local videos (e.g. silent screen recordings), fall back to visual contact sheets.
                if source_type == "LOCAL":
                    evidence_mode = FULL_MEDIA
                    context.fenced_write(
                        lambda conn, t: conn.execute(
                            "UPDATE tasks SET evidence_mode=%s, combine_visual=true WHERE id=%s",
                            (FULL_MEDIA, t["id"]),
                        )
                    )
                    prepared = prepare_media(
                        media_path,
                        work_dir,
                        media_info=media_info,
                        extract_audio=False,
                        checkpoint=lambda: _check(context),
                    )
                    frames = _load_visual_frames(prepared)
                    limitations = prepared.limitations
                else:
                    raise AdapterError("no_speech")
        if evidence_mode == AUDIO_ONLY:
            limitations = ("Use only the speech transcription. Visuals were not analyzed.",)

    else:
        assert media_path is not None
        needs_asr = has_audio and not transcript_segs
        if needs_asr:
            def do_visual():
                return prepare_media(
                    media_path,
                    work_dir,
                    media_info=media_info,
                    extract_audio=False,
                    checkpoint=lambda: _check(context),
                )

            def do_audio_and_asr():
                audio, silent, _ = prepare_audio_only(
                    media_path,
                    work_dir,
                    media_info=media_info,
                    checkpoint=lambda: _check(context),
                )
                if silent or audio is None:
                    return ()
                context.set_stage("TRANSCRIBING")
                return _run_asr(context, adapter, audio, duration, task)

            with ThreadPoolExecutor(max_workers=2) as pool:
                vis_future = pool.submit(do_visual)
                asr_future = pool.submit(do_audio_and_asr)
                prepared = vis_future.result()
                transcript_segs = asr_future.result()
        else:
            prepared = prepare_media(
                media_path,
                work_dir,
                media_info=media_info,
                extract_audio=False,
                checkpoint=lambda: _check(context),
            )
        limitations = prepared.limitations
        frames = _load_visual_frames(prepared)

    request = ModelRequest(
        duration_seconds=duration,
        frames=frames,
        limitations=limitations,
        language=output_language,
        note_style=note_style,
        extra_prompt=extra_prompt,
        timeout_seconds=timeout,
        task_id=str(context.id),
        transcript=transcript_segs,
    )
    return request, (evidence_mode == FULL_MEDIA)


def execute_task(context, adapter) -> dict:
    """Execute one claimed task attempt end-to-end."""
    settings = get_settings()
    settings.work_dir.mkdir(parents=True, exist_ok=True)

    try:
        _check(context)
        task, original_asset = _load_attempt_context(context)
        with tempfile.TemporaryDirectory(prefix="task-", dir=settings.work_dir) as tmp:
            work_dir = Path(tmp)
            request, visual_mode = _prepare_evidence(context, adapter, task, original_asset, work_dir)
            _ensure_model_call(context, adapter)
            context.set_stage("SUMMARIZING")
            deadline = time.monotonic() + request.timeout_seconds
            checkpoint = _deadline_checkpoint(context, deadline)
            phase = lambda value, job_id=None: _record_phase(context, value, job_id)

            try:
                if visual_mode and request.frames:
                    cached = task.get("visual_facts_cache")
                    cache_state = dict(cached) if isinstance(cached, dict) else {}
                    cache_state["batches"] = dict(cache_state.get("batches") or {})

                    def on_batch_complete(cache_key: str, number: int, entry: dict):
                        if cache_state.get("key") != cache_key:
                            cache_state["key"] = cache_key
                            cache_state["batches"] = {}
                        cache_state["batches"][str(number)] = entry
                        context.fenced_write(
                            lambda conn, t: conn.execute(
                                "UPDATE tasks SET visual_facts_cache=%s WHERE id=%s AND user_id=%s",
                                (Jsonb(cache_state), t["id"], t["user_id"]),
                            )
                        )

                    response = summarize_visual(
                        request,
                        adapter,
                        lambda batch, b_deadline: adapter.analyze(
                            batch,
                            _deadline_checkpoint(context, b_deadline),
                            phase,
                            deadline=b_deadline,
                        ),
                        lambda: _check(context),
                        deadline=deadline,
                        cached_batches=cached,
                        on_batch_complete=on_batch_complete,
                    )
                    if cached is not None or cache_state.get("batches"):
                        context.fenced_write(
                            lambda conn, t: conn.execute(
                                "UPDATE tasks SET visual_facts_cache=NULL WHERE id=%s AND user_id=%s",
                                (t["id"], t["user_id"]),
                            )
                        )
                else:
                    response = adapter.analyze(request, checkpoint, phase, deadline=deadline)

                _check(context)
                validate_response(response, request.duration_seconds)
                _record_finish(context, "SUCCEEDED", response=response)
                with context._settle_lock:
                    if context.cancelled.is_set() or context.settled.is_set():
                        raise ProcessingCancelled("Processing cancelled")
                    metadata = result_service.publish(
                        context.id,
                        context.generation,
                        context.worker_id,
                        response.candidate,
                        subtitles=request.transcript,
                    )
                    context.settled.set()
                    return metadata
            except AdapterError as error:
                if error.kind == "cancelled":
                    raise ProcessingCancelled("Processing cancelled") from None
                _record_finish(context, "FAILED", error=error)
                raise
            except ProcessingCancelled:
                raise
            except OutputError:
                _record_finish(context, "FAILED", error=AdapterError("invalid_response"))
                context.fail("INTERNAL", "OUTPUT_INVALID")
                raise
            except Exception:
                err = AdapterError("internal")
                _record_finish(context, "FAILED", error=err)
                raise err from None
    except ProcessingCancelled:
        raise
    except AlreadyAnalyzed:
        raise
    except InputError as error:
        logger.warning("Task %s failed media validation: code=%s", context.id, error.code)
        context.fail("USER_INPUT", error.code)
        raise
    except SourceError as error:
        category = "EXTERNAL_TIMEOUT" if error.status == 504 else "EXTERNAL_UNAVAILABLE" if error.status >= 500 else "USER_INPUT"
        logger.warning("Task %s failed source fetch: code=%s category=%s", context.id, error.code, category)
        context.fail(category, error.code)
        raise
    except PreprocessError as error:
        if error.code == "PREPROCESS_CANCELLED":
            raise ProcessingCancelled("Processing cancelled") from None
        logger.warning("Task %s failed preprocess: code=%s category=%s", context.id, error.code, error.category)
        context.fail(error.category, error.code)
        raise
    except AdapterError as error:
        if error.kind == "cancelled":
            raise ProcessingCancelled("Processing cancelled") from None
        try:
            _record_finish(context, "FAILED", error=error)
        except Exception:
            pass
        code = "ASR_PROVIDER_REQUIRED" if error.diagnostic_reason == "asr_provider_required" else "MODEL_" + error.kind.upper()
        logger.warning(
            "Task %s failed: kind=%s category=%s reason=%s",
            context.id,
            error.kind,
            error.failure_category,
            error.diagnostic_reason,
        )
        context.fail(error.failure_category, code)
        raise
    except Exception:
        logger.exception("Unhandled worker processing error for task %s", context.id)
        context.fail("INTERNAL", "PROCESSING_FAILED")
        raise
