"""Private media -> model candidate. Final output validation belongs to results.publish."""

from contextlib import contextmanager
from dataclasses import replace
import logging
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from psycopg.types.json import Jsonb

from app import maintenance, object_store, tasks
from app.bilibili_evidence import (
    AUDIO,
    AUDIO_BYTES,
    FULL,
    MAX_TRANSCRIPT_BYTES,
    SUBTITLES,
    VISUAL_BYTES,
    parse_subtitles,
    segments,
)
from app.dashscope_transport import valid_identifier as _tag
from app.media import MAX_BYTES
from app.media_exec import PreprocessError
from app.model_adapter import (
    AdapterError,
    AudioEvidence,
    ModelRequest,
    ModelResponse,
    TokenUsage,
    TranscriptSegment,
    VisualEvidence,
    validate_response,
    validate_usage,
)
from app.preprocess import PreparedAudio, prepare_media
from app.subtitles import extract_embedded_subtitles

logger = logging.getLogger(__name__)


class ProcessingCancelled(Exception):
    pass


class AlreadyAnalyzed(AdapterError):
    """This attempt already owns a call; never re-execute or change task state."""

    def __init__(self):
        super().__init__("internal")


def _check(context):
    maintenance.ensure_open()
    if context.cancelled.is_set() or context.checkpoint() is False:
        raise ProcessingCancelled("Processing cancelled")
    return True


def workspace_root() -> Path:
    root = Path(os.getenv("PROCESSING_WORK_DIR", "/var/lib/video-summary-app/processing"))
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if root.is_symlink():
        raise ValueError("Unsafe workspace root")
    return root.resolve()


def workspace_backend() -> str:
    import hashlib

    root = workspace_root()
    st = root.stat()
    return "WORKSPACE:" + hashlib.sha256((str(root) + ":" + str(st.st_dev) + ":" + str(st.st_ino)).encode()).hexdigest()


def workspace_path(key: str) -> tuple[Path, int]:
    match = re.fullmatch(r"local-workspace/([0-9]+)/([0-9a-f]{32})", key)
    if not match:
        raise ValueError("Invalid workspace key")
    return workspace_root() / match.group(2), int(match.group(1))


def remove_workspace(path: Path) -> None:
    maintenance.ensure_open()
    if path.is_symlink():
        raise ValueError("Unsafe workspace link")
    elif path.exists():
        for directory, dirs, files in os.walk(path, topdown=False, followlinks=False):
            for name in files:
                maintenance.ensure_open()
                (Path(directory) / name).unlink()
            for name in dirs:
                maintenance.ensure_open()
                child = Path(directory) / name
                if child.is_symlink():
                    child.unlink()
                else:
                    child.rmdir()
        maintenance.ensure_open()
        path.rmdir()


def _clean_registered(asset_id, key) -> bool:
    if not maintenance.ready():
        return False  # Registered locator remains for later recovery.
    try:
        path, _ = workspace_path(key)
        _remove_workspace(path)
        with tasks.connect() as c:
            c.execute(
                "UPDATE media_assets SET cleanup_state='DELETED',deleted_at=now() WHERE id=%s AND storage_key=%s AND asset_kind='PROCESSING_WORKSPACE'",
                (asset_id, key),
            )
        return True
    except Exception:
        try:
            with tasks.connect() as c:
                c.execute("UPDATE media_assets SET cleanup_state='FAILED' WHERE id=%s AND storage_key=%s", (asset_id, key))
        except Exception:
            pass
        return False


def recover_workspaces():
    maintenance.ensure_open()
    from app import task_locks
    from app.cleanup import io_activity

    if not task_locks.producer_ready():
        return []
    with tasks.connect() as c:
        rows = c.execute(
            "SELECT * FROM media_assets WHERE asset_kind='PROCESSING_WORKSPACE' AND cleanup_state<>'DELETED'"
        ).fetchall()
        maintenance.ensure_open()
    recovered = []
    for row in rows:
        try:
            with task_locks.cleanup_global(), task_locks.exclusive(row["task_id"]), io_activity(row["id"]):
                with tasks.connect() as c:
                    task = c.execute("SELECT * FROM tasks WHERE id=%s", (row["task_id"],)).fetchone()
                    if not task or task["user_id"] != row["user_id"]:
                        continue
                    if task["status"] == "PROCESSING" and not task["deletion_requested_at"] and not task["deleted_at"]:
                        continue
                    maintenance.ensure_open()
                if row["storage_backend"] != workspace_backend():
                    continue
                if _clean_registered(row["id"], row["storage_key"]):
                    recovered.append(str(row["id"]))
        except task_locks.LockBusy:
            continue
    return recovered


@contextmanager
def workspace_scope(context):
    identifier = uuid4().hex
    key = f"local-workspace/{context.generation}/{identifier}"

    def register(c, task):
        return c.execute(
            "INSERT INTO media_assets(task_id,user_id,asset_kind,storage_key,storage_backend) VALUES (%s,%s,'PROCESSING_WORKSPACE',%s,%s) RETURNING id",
            (task["id"], task["user_id"], key, workspace_backend()),
        ).fetchone()["id"]

    asset = context.fenced_write(register)
    path, _ = workspace_path(key)
    try:
        # Directory creation shares the task fence, so a paused old Worker
        # cannot recreate its registered workspace after deletion.
        context.fenced_write(lambda c, task: path.mkdir(mode=0o700))
        yield path
    finally:
        if maintenance.ready() and not _clean_registered(asset, key):
            raise AdapterError("internal")


# Compatibility aliases retained for unit tests.
_root = workspace_root
_workspace_path = workspace_path
_remove_workspace = remove_workspace
_workspace = workspace_scope


def download_original(key, path, checkpoint, *, inline_limit=None):
    maintenance.ensure_open()
    response = object_store.client().get_object(Bucket=object_store.bucket(), Key=key)
    body = response["Body"]
    expected = response.get("ContentLength")
    total = 0
    deadline = time.monotonic() + 1800
    try:
        if type(expected) is not int or not 0 < expected <= MAX_BYTES:
            raise AdapterError("internal")
        if inline_limit is not None and expected > inline_limit:
            raise AdapterError("inline_video_too_large")
        limit = MAX_BYTES if inline_limit is None else inline_limit
        with path.open("xb") as target:
            while True:
                checkpoint()
                if time.monotonic() > deadline:
                    raise AdapterError("internal")
                chunk = body.read(min(1024 * 1024, limit - total + 1))
                maintenance.ensure_open()
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise AdapterError("internal")
                target.write(chunk)
        if total != expected:
            raise AdapterError("internal")
    finally:
        body.close()


def _record_finish(context, status, response=None, error=None):
    maintenance.ensure_open()
    usage = response.usage if response is not None else error.usage if error is not None else TokenUsage()
    request_id = response.request_id if response is not None else error.request_id if error is not None else None
    try:
        validate_usage(usage)
        if request_id is not None:
            request_id = _tag(request_id)
    except AdapterError:
        usage = TokenUsage()
        request_id = None

    diagnostic_reason = getattr(error, "diagnostic_reason", None) if error is not None else None
    if isinstance(diagnostic_reason, str):
        diagnostic_reason = " ".join(diagnostic_reason.replace("\x00", "").split()).strip()[:512] or None
    else:
        diagnostic_reason = None

    def write(c, task):
        c.execute(
            """UPDATE model_calls SET status=%s,request_id=%s,input_tokens=%s,output_tokens=%s,cached_tokens=%s,estimated_cost=%s,currency=%s,model_version=COALESCE(%s,model_version),adapter_version=COALESCE(%s,adapter_version),error_category=%s,diagnostic_reason=%s,finished_at=now() WHERE task_id=%s AND lease_generation=%s""",
            (
                status,
                request_id,
                usage.input_tokens,
                usage.output_tokens,
                usage.cached_tokens,
                usage.estimated_cost,
                usage.currency,
                response.model_version if response else None,
                response.adapter_version if response else None,
                error.failure_category if error else None,
                diagnostic_reason,
                task["id"],
                context.generation,
            ),
        )

    context.fenced_write(write)


def _read_frame(context, path):
    _check(context)
    data = path.read_bytes()
    _check(context)
    return data


class _AudioReader:
    """An owned audio stream that checks the maintenance gate around file I/O."""

    def __init__(self, context, path):
        self.context = context
        self._check()
        self.stream = path.open("rb")
        try:
            self._check()
        except BaseException:
            self.stream.close()
            raise

    def _check(self):
        # The adapter checkpoint and Worker heartbeat already check the lease.
        maintenance.ensure_open()
        if self.context.cancelled.is_set():
            raise ProcessingCancelled("Processing cancelled")

    def read(self, size=-1):
        try:
            self._check()
            data = self.stream.read(size)
            self._check()
            return data
        except BaseException:
            self.close()
            raise

    def close(self):
        self.stream.close()

    @property
    def closed(self):
        return self.stream.closed

    def __enter__(self):
        try:
            self._check()
            return self
        except BaseException:
            self.close()
            raise

    def __exit__(self, *args):
        self.close()


def _deepseek_phase(context, phase, job_id=None):
    def write(connection, task):
        connection.execute(
            "UPDATE model_calls SET deepseek_phase=%s, asr_provider_task_id=COALESCE(%s,asr_provider_task_id) "
            "WHERE task_id=%s AND lease_generation=%s",
            (phase, job_id, task["id"], context.generation),
        )

    context.fenced_write(write)


def _deadline_checkpoint(context, deadline):
    def check():
        _check(context)
        if time.monotonic() > deadline:
            raise AdapterError("timeout")
        return True

    return check


def _load_attempt_sources(context):
    def source(c, task):
        if c.execute(
            "SELECT id FROM model_calls WHERE task_id=%s AND lease_generation=%s",
            (task["id"], context.generation),
        ).fetchone():
            raise AlreadyAnalyzed()
        row = c.execute(
            "SELECT storage_key,has_audio FROM media_assets WHERE task_id=%s AND user_id=%s AND asset_kind='ORIGINAL' AND cleanup_state='REGISTERED' ORDER BY created_at,id LIMIT 1",
            (task["id"], task["user_id"]),
        ).fetchone()
        if row is None:
            raise AdapterError("internal")
        subtitle = None
        if task["input_kind"] == "BILIBILI" and task.get("bilibili_evidence") == FULL:
            subtitle = c.execute(
                """SELECT storage_key FROM media_assets WHERE task_id=%s AND user_id=%s
                AND asset_kind='BILIBILI_SUBTITLES' AND cleanup_state='REGISTERED'""",
                (task["id"], task["user_id"]),
            ).fetchone()
        return row, subtitle, task

    return context.fenced_write(source)


def _resolve_call_timeout(*, evidence_adapter: bool) -> float:
    if evidence_adapter:
        return int(os.getenv("DEEPSEEK_SUMMARY_TIMEOUT_SECONDS", "3600"))
    return float(os.getenv("MODEL_ADAPTER_TIMEOUT_SECONDS", "120"))


def _stage_bilibili_visual(
    context, adapter, original, directory, key, has_audio, duration, subtitle_asset, language, timeout,
    *, note_style="detailed", extra_prompt="", cached_transcript=None,
):
    from app.bilibili_visual import ensure_space, prepare_visual

    if duration is None:
        raise AdapterError("input")
    duration = float(duration)
    ensure_space(directory, VISUAL_BYTES + AUDIO_BYTES)

    def local_checkpoint():
        if context.cancelled.is_set():
            raise ProcessingCancelled("Processing cancelled")

    download_original(key, original, local_checkpoint, inline_limit=VISUAL_BYTES)
    transcript = ()
    if subtitle_asset:
        subtitle = directory / "subtitle.json"
        download_original(subtitle_asset["storage_key"], subtitle, local_checkpoint, inline_limit=MAX_TRANSCRIPT_BYTES)
        transcript = parse_subtitles(subtitle.read_bytes(), duration)
        subtitle.unlink()
    elif cached_transcript:
        transcript = segments(cached_transcript, duration)
    frames, visual_audio = prepare_visual(original, duration, needs_audio=has_audio and not transcript, checkpoint=local_checkpoint)
    limitations = [
        "Up to 1000 time points span the video, normally about six seconds apart. "
        "Repeated frames may be omitted. Blank cells are padding. "
        "Events between samples may be missing."
    ]
    request = ModelRequest(
        float(duration),
        frames,
        language=language,
        note_style=note_style,
        extra_prompt=extra_prompt,
        timeout_seconds=timeout,
        limitations=tuple(limitations),
        prompt_version=adapter.prompt_version,
        task_id=str(context.id),
        transcript=tuple(TranscriptSegment(*item) for item in transcript),
    )
    return request, "bilibili-contact-sheets-v1", visual_audio, None


def _stage_bilibili_text(
    context, adapter, original, key, kind, task, duration, language, timeout,
    *, note_style="detailed", extra_prompt="",
):
    if duration is None:
        raise AdapterError("input")
    transcript = task.get("bilibili_transcript")
    if kind == SUBTITLES:
        download_original(key, original, lambda: _check(context), inline_limit=MAX_TRANSCRIPT_BYTES)
        transcript = parse_subtitles(original.read_bytes(), float(duration))
    elif transcript is None:
        download_original(key, original, lambda: _check(context), inline_limit=64 * 1024 * 1024)
    else:
        transcript = segments(transcript, float(duration))
    request = ModelRequest(
        float(duration),
        (),
        language=language,
        note_style=note_style,
        extra_prompt=extra_prompt,
        timeout_seconds=timeout,
        prompt_version=adapter.prompt_version,
        task_id=str(context.id),
        transcript=tuple(TranscriptSegment(*item) for item in (transcript or ())),
    )
    return request, "bilibili-text-evidence-v1", None, None


def _stage_local_evidence(
    context, adapter, original, directory, key, timeout,
    *, language="zh", note_style="detailed", extra_prompt="", policy_version="deepseek-first-track-aac-v2",
):
    from app.deepseek_adapter import MAX_FRAMES, MAX_FRAME_BYTES

    download_original(key, original, lambda: _check(context))
    prepared = prepare_media(original, directory, checkpoint=lambda: _check(context), max_frames=MAX_FRAMES)
    if not prepared.frames or any(frame.path.stat().st_size > MAX_FRAME_BYTES for frame in prepared.frames):
        raise AdapterError("evidence_budget")
    frames = tuple(VisualEvidence(f.timestamp_seconds, _read_frame(context, f.path)) for f in prepared.frames)
    request = ModelRequest(
        prepared.duration_seconds,
        frames,
        limitations=prepared.limitations,
        prompt_version=adapter.prompt_version,
        language=language,
        note_style=note_style,
        extra_prompt=extra_prompt,
        timeout_seconds=timeout,
    )
    return request, policy_version, None, prepared


def _stage_offline_evidence(
    context, original, directory, key, language, timeout,
    *, note_style="detailed", extra_prompt="",
):
    download_original(key, original, lambda: _check(context))
    prepared = prepare_media(original, directory, checkpoint=lambda: _check(context))
    request = ModelRequest(
        prepared.duration_seconds,
        tuple(VisualEvidence(f.timestamp_seconds, _read_frame(context, f.path), track_index=getattr(f, "track_index", 0)) for f in prepared.frames),
        tuple(
            AudioEvidence(
                a.start_seconds,
                a.end_seconds,
                lambda p=a.path: _AudioReader(context, p),
                track_index=getattr(a, "track_index", i),
            )
            for i, a in enumerate(prepared.audio_tracks)
        ),
        tuple(prepared.limitations),
        language=language,
        note_style=note_style,
        extra_prompt=extra_prompt,
        timeout_seconds=timeout,
    )
    return request, prepared.policy_version, None, prepared


def _enrich_evidence(
    context,
    adapter,
    request,
    original,
    phase,
    *,
    kind,
    visual_bilibili,
    evidence_adapter,
    text_only,
    visual_audio,
    prepared,
    requested_asr_model=None,
):
    from app.asr_adapter import ASR_SECONDS, build_asr_adapter
    from app.model_selection import model_calls_enabled

    if (kind == AUDIO or (visual_bilibili and visual_audio is not None)) and not request.transcript:
        if not model_calls_enabled():
            raise AdapterError("unavailable")
        # Use the modular ASR registry when a DashScope key is configured; preserve
        # test-adapter fallback when unit tests inject a stub adapter without a key.
        api_key = os.getenv("DASHSCOPE_API_KEY", "").strip()
        if requested_asr_model and api_key:
            asr = build_asr_adapter(requested_asr_model, api_key)
        else:
            asr = adapter if evidence_adapter else build_asr_adapter(requested_asr_model, api_key)
        audio = visual_audio if visual_bilibili else PreparedAudio(original, 0, request.duration_seconds, 0)
        url = asr.upload_audio(audio.path, lambda: _check(context))
        check = _deadline_checkpoint(context, time.monotonic() + ASR_SECONDS)
        transcribed = asr.transcribe(url, audio, request.duration_seconds, check, phase)
        if not transcribed and not visual_bilibili:
            raise AdapterError("no_speech")
        if transcribed:
            try:
                cues = segments([[s.start_seconds, s.end_seconds, s.text] for s in transcribed], request.duration_seconds)
            except ValueError:
                raise AdapterError("invalid_response") from None
            if kind == AUDIO or visual_bilibili:
                context.fenced_write(
                    lambda c, t: c.execute(
                        "UPDATE tasks SET bilibili_transcript=%s WHERE id=%s AND user_id=%s",
                        (Jsonb(cues), t["id"], t["user_id"]),
                    )
                )
            return replace(request, transcript=tuple(TranscriptSegment(*cue) for cue in cues))
    elif evidence_adapter and not text_only and not visual_bilibili and prepared.audio is not None:
        api_key = os.getenv("DASHSCOPE_API_KEY", "").strip()
        asr = build_asr_adapter(requested_asr_model, api_key) if (requested_asr_model and api_key) else adapter
        url = asr.upload_audio(prepared.audio.path, lambda: _check(context))
        asr_check = _deadline_checkpoint(context, time.monotonic() + ASR_SECONDS)
        transcript = asr.transcribe(url, prepared.audio, prepared.duration_seconds, asr_check, phase)
        return replace(request, transcript=transcript)
    return request


def _invoke_adapter(context, adapter, request, phase, *, visual_bilibili, evidence_adapter, cached_visual_facts=None):
    deadline = time.monotonic() + request.timeout_seconds
    checkpoint = _deadline_checkpoint(context, deadline)
    if visual_bilibili:
        from app.bilibili_visual import SUMMARY_SECONDS
        from app.visual_summary import summarize_visual

        dynamic_budget = min(request.timeout_seconds, max(SUMMARY_SECONDS, len(request.frames) * 45 + 300))
        deadline = time.monotonic() + dynamic_budget
        cache_state = dict(cached_visual_facts) if isinstance(cached_visual_facts, dict) else {}
        if not isinstance(cache_state.get("batches"), dict):
            cache_state["batches"] = {}
        else:
            cache_state["batches"] = dict(cache_state["batches"])

        def on_batch_complete(cache_key, number, entry):
            if cache_state.get("key") != cache_key:
                cache_state["key"] = cache_key
                cache_state["batches"] = {}
            cache_state["batches"][str(number)] = entry
            context.fenced_write(
                lambda c, t: c.execute(
                    "UPDATE tasks SET visual_facts_cache=%s WHERE id=%s AND user_id=%s",
                    (Jsonb(cache_state), t["id"], t["user_id"]),
                )
            )

        def invoke(batch, batch_deadline):
            check = _deadline_checkpoint(context, batch_deadline)
            return adapter.analyze(batch, check, phase, deadline=batch_deadline)

        response = summarize_visual(
            request,
            adapter,
            invoke,
            lambda: _check(context),
            deadline=deadline,
            cached_batches=cached_visual_facts,
            on_batch_complete=on_batch_complete,
        )
        if cached_visual_facts is not None or cache_state.get("batches"):
            context.fenced_write(
                lambda c, t: c.execute(
                    "UPDATE tasks SET visual_facts_cache=NULL WHERE id=%s AND user_id=%s",
                    (t["id"], t["user_id"]),
                )
            )
    elif evidence_adapter:
        response = adapter.analyze(request, checkpoint, phase, deadline=deadline)
    else:
        response = adapter.analyze(request, checkpoint=checkpoint)
    _check(context)
    if time.monotonic() > deadline:
        try:
            usage = validate_usage(response.usage)
            request_id = _tag(response.request_id)
        except (AdapterError, AttributeError):
            usage = TokenUsage()
            request_id = None
        raise AdapterError("timeout", request_id=request_id, usage=usage)
    return response


def _validate_and_record(context, request, response) -> ModelResponse:
    validate_response(response, request.duration_seconds)
    _tag(response.request_id)
    _tag(response.model_version)
    _tag(response.adapter_version)
    visual = {f.track_index for f in request.frames}
    audio = {a.track_index for a in request.audio_tracks}
    for observation in response.observations:
        if observation.modality == "audio" and observation.track_index not in audio:
            raise AdapterError("invalid_response")
        if observation.modality == "visual" and observation.track_index not in visual:
            raise AdapterError("invalid_response")
    _record_finish(context, "SUCCEEDED", response=response)
    return response


def _prepare_and_analyze(context, adapter, language="zh") -> ModelResponse:
    """One adapter attempt; never invokes complete or automatically retries."""
    maintenance.ensure_open()
    from app.deepseek_adapter import DeepSeekModelAdapter
    from app.qwen_adapter import QwenModelAdapter

    qwen = isinstance(adapter, QwenModelAdapter)
    evidence_adapter = isinstance(adapter, (QwenModelAdapter, DeepSeekModelAdapter))
    try:
        _check(context)
        original_asset, subtitle_asset, task = _load_attempt_sources(context)
        key, has_audio = original_asset["storage_key"], original_asset["has_audio"]
        duration = task.get("duration_seconds")
        output_language = task.get("output_language") or language
        note_style = task.get("note_style") or "detailed"
        extra_prompt = task.get("extra_prompt") or ""
        kind = task.get("bilibili_evidence", FULL)
        text_only = kind in (SUBTITLES, AUDIO)
        visual_bilibili = (
            kind == FULL
            and task["input_kind"] == "BILIBILI"
            and evidence_adapter
        )
        with _workspace(context) as directory:
            original = directory / ("audio.m4a" if kind == AUDIO else "original")
            timeout = _resolve_call_timeout(evidence_adapter=evidence_adapter)
            embedded_subtitles = ()
            if visual_bilibili:
                request, policy_version, visual_audio, prepared = _stage_bilibili_visual(
                    context, adapter, original, directory, key, has_audio, duration, subtitle_asset, output_language, timeout,
                    note_style=note_style, extra_prompt=extra_prompt,
                    cached_transcript=task.get("bilibili_transcript"),
                )
            elif text_only:
                request, policy_version, visual_audio, prepared = _stage_bilibili_text(
                    context, adapter, original, key, kind, task, duration, output_language, timeout,
                    note_style=note_style, extra_prompt=extra_prompt,
                )
            elif evidence_adapter:
                request, policy_version, visual_audio, prepared = _stage_local_evidence(
                    context, adapter, original, directory, key, timeout,
                    language=output_language, note_style=note_style, extra_prompt=extra_prompt,
                    policy_version="qwen-first-track-aac-v1" if qwen else "deepseek-first-track-aac-v2",
                )
            else:
                request, policy_version, visual_audio, prepared = _stage_offline_evidence(
                    context, original, directory, key, output_language, timeout,
                    note_style=note_style, extra_prompt=extra_prompt,
                )
            if not 0 < request.timeout_seconds <= 3600:
                raise AdapterError("internal")
            model = _tag(adapter.model_version)
            version = _tag(adapter.adapter_version)

            def begin(c, current_task):
                attempt = c.execute(
                    "SELECT id FROM task_attempts WHERE task_id=%s AND lease_generation=%s",
                    (current_task["id"], context.generation),
                ).fetchone()
                row = c.execute(
                    """INSERT INTO model_calls(task_id,user_id,attempt_id,lease_generation,status,model_version,adapter_version,prompt_version,policy_version) VALUES (%s,%s,%s,%s,'RUNNING',%s,%s,%s,%s) ON CONFLICT (task_id,lease_generation) DO NOTHING RETURNING id""",
                    (
                        current_task["id"],
                        current_task["user_id"],
                        attempt["id"],
                        context.generation,
                        model,
                        version,
                        request.prompt_version,
                        policy_version,
                    ),
                ).fetchone()
                if row is None:
                    raise AlreadyAnalyzed()

            context.fenced_write(begin)
            try:
                def phase(value, job_id=None):
                    _deepseek_phase(context, value, job_id)

                request = _enrich_evidence(
                    context,
                    adapter,
                    request,
                    original,
                    phase,
                    kind=kind,
                    visual_bilibili=visual_bilibili,
                    evidence_adapter=evidence_adapter,
                    text_only=text_only,
                    visual_audio=visual_audio,
                    prepared=prepared,
                    requested_asr_model=task.get("requested_asr_model"),
                )
                if evidence_adapter and not text_only and not visual_bilibili and not request.transcript and original.exists():
                    embedded_subtitles = extract_embedded_subtitles(
                        original, request.duration_seconds, checkpoint=lambda: _check(context)
                    )
                response = _invoke_adapter(
                    context,
                    adapter,
                    request,
                    phase,
                    visual_bilibili=visual_bilibili,
                    evidence_adapter=evidence_adapter,
                    cached_visual_facts=task.get("visual_facts_cache"),
                )
                validated = _validate_and_record(context, request, response)
                resolved_subtitles = request.transcript or embedded_subtitles
                return replace(validated, subtitles=resolved_subtitles) if resolved_subtitles else validated
            except AdapterError as error:
                if error.kind == "cancelled":
                    raise ProcessingCancelled("Processing cancelled") from None
                _record_finish(context, "FAILED", error=error)
                raise
            except ProcessingCancelled:
                raise
            except Exception:
                error = AdapterError("internal")
                _record_finish(context, "FAILED", error=error)
                raise error from None
    except ProcessingCancelled:
        raise
    except PreprocessError as error:
        if error.code == "PREPROCESS_CANCELLED":
            raise ProcessingCancelled("Processing cancelled") from None
        mapped = AdapterError("internal")
        context.fail(mapped.failure_category, "PREPROCESS_FAILED")
        raise mapped from None
    except AlreadyAnalyzed:
        raise
    except AdapterError as error:
        if error.kind == "cancelled":
            raise ProcessingCancelled("Processing cancelled") from None
        context.fail(error.failure_category, "MODEL_" + error.kind.upper())
        raise
    except Exception:
        context.fail("INTERNAL", "PROCESSING_FAILED")
        raise AdapterError("internal") from None


def prepare_and_analyze(context, adapter, language="zh") -> ModelResponse:
    from app.task_locks import producer

    with producer(context.id):
        return _prepare_and_analyze(context, adapter, language)
