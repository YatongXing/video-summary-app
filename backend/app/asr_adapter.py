"""Modular ASR adapter protocol, DashScope file-transcription adapter, and registry."""
from dataclasses import dataclass
import os
import re
import time
from typing import Callable, Protocol
from urllib.parse import urlencode, urlsplit

from app import http_transport, maintenance
from app.dashscope_transport import DASHSCOPE_HOST
from app.http_transport import (
    ProviderStatus,
    RequestTransportTimeout,
    encode_json_payload,
    valid_identifier as _identifier,
)
from app.model_adapter import AdapterError, TranscriptSegment
from app.qianwen_temp_upload import upload_audio

DEFAULT_ASR_MODEL = 'qwen-audio-3.1-asr-flash-filetrans'
ASR_PATH = '/api/v1/services/audio/asr/transcription'
ASR_SECONDS = 600
ASR_NO_WORDS = 'ASR_RESPONSE_HAVE_NO_WORDS'
MAX_TRANSCRIPT_BYTES = 512 * 1024
ASR_MODEL_ID_PATTERN = re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')

PREDEFINED_ASR_MODELS = (
    ('qwen-audio-3.1-asr-flash-filetrans', 'Qwen-Audio-3.1-ASR', True),
    ('qwen-audio-3.0-asr-flash-filetrans', 'Qwen-Audio-3.0-ASR', False),
    ('fun-asr', 'Fun-ASR', False),
    ('fun-asr-flash-2026-06-15', 'Fun-ASR-Flash', False),
)


class AsrAdapter(Protocol):
    model_version: str

    def upload_audio(self, path, checkpoint: Callable[[], bool]) -> str: ...

    def transcribe(
        self,
        audio_url: str,
        audio,
        duration: float,
        checkpoint: Callable[[], bool],
        phase: Callable[..., None],
    ) -> tuple[TranscriptSegment, ...]: ...


@dataclass(frozen=True)
class AsrModelSpec:
    id: str
    display_name: str
    enabled: Callable[[], bool]
    adapter_factory: Callable[[str], AsrAdapter] | None = None
    is_default: bool = False


def result_location(url: str, asr_model: str = DEFAULT_ASR_MODEL) -> tuple[str, str]:
    """Validate DashScope OSS transcription result URL for a specific ASR model ID."""
    if not isinstance(url, str):
        raise AdapterError('invalid_response')
    try:
        location = urlsplit(url)
    except ValueError:
        raise AdapterError('invalid_response') from None
    provider_path = re.fullmatch(
        rf'/prod/{re.escape(asr_model)}/[0-9]{{8}}/[0-9]{{2}}%3[Aa][0-9]{{2}}/[A-Za-z0-9_-]+\.json',
        location.path,
    )
    if (
        location.scheme != 'https'
        or not re.fullmatch(
            r'dashscope-result-[a-z0-9-]+\.oss-cn-[a-z0-9-]+\.aliyuncs\.com',
            location.netloc,
        )
        or not (location.path.startswith('/pre/filetrans-') or provider_path)
        or not location.query
        or location.fragment
    ):
        raise AdapterError('invalid_response')
    return location.netloc, location.path + '?' + location.query


def _transcript(document, audio, duration):
    tracks = document.get('transcripts')
    if not isinstance(tracks, list) or len(tracks) != 1 or not isinstance(tracks[0], dict):
        raise AdapterError('invalid_response')
    track = tracks[0]
    if type(track.get('channel_id')) is not int or track['channel_id'] != 0:
        raise AdapterError('invalid_response')
    sentences = track.get('sentences')
    if not isinstance(sentences, list):
        raise AdapterError('invalid_response')
    segments = []
    previous = -1
    for sentence in sentences:
        if not isinstance(sentence, dict):
            raise AdapterError('invalid_response')
        start, end, text = (sentence.get(k) for k in ('begin_time', 'end_time', 'text'))
        if (type(start) is not int or type(end) is not int or not 0 <= start <= end
                or start < previous or not isinstance(text, str) or not text.strip() or '\x00' in text):
            raise AdapterError('invalid_response')
        first = audio.start_seconds + start / 1000
        last = audio.start_seconds + end / 1000
        limit = min(audio.end_seconds, duration)
        if first > limit + .05 or last > limit + .05:
            raise AdapterError('invalid_response')
        segments.append(TranscriptSegment(min(first, limit), min(last, limit), text))
        previous = start
    if len(encode_json_payload([[s.start_seconds, s.end_seconds, s.text] for s in segments])) > MAX_TRANSCRIPT_BYTES:
        raise AdapterError('evidence_budget')
    return tuple(segments)


def _asr_has_no_words(reply, output):
    results = output.get('results', [])
    if not isinstance(results, list) or any(
            not isinstance(result, dict) or result.get('subtask_status') != 'FAILED' for result in results):
        return False
    codes = [item.get('code') for item in (reply, output, *results) if item.get('code')]
    return bool(codes) and all(code == ASR_NO_WORDS for code in codes)


class DashScopeFileTransAsrAdapter:
    """Async DashScope file-transcription adapter supporting Qwen-Audio and Fun-ASR models."""

    def __init__(self, api_key: str, *, model_version: str = DEFAULT_ASR_MODEL, host: str = DASHSCOPE_HOST):
        if not isinstance(model_version, str) or not ASR_MODEL_ID_PATTERN.fullmatch(model_version):
            raise ValueError(f'Invalid ASR model ID: {model_version!r}')
        self.model_version = model_version
        self._host = host
        self._headers = {'Authorization': 'Bearer ' + api_key, 'Content-Type': 'application/json'}

    def _api(self, method: str, path: str, checkpoint, body=None, *, temporary_audio: bool = False):
        headers = self._headers
        if temporary_audio:
            headers = {**headers, 'X-DashScope-Async': 'enable', 'X-DashScope-OssResourceResolve': 'enable'}
        return http_transport.json_request(
            self._host,
            method,
            path,
            headers,
            None if body is None else encode_json_payload(body),
            checkpoint,
        )

    def upload_audio(self, path, checkpoint) -> str:
        policy_path = '/api/v1/uploads?' + urlencode({'action': 'getPolicy', 'model': self.model_version})
        return upload_audio(path, lambda check: self._api('GET', policy_path, check), checkpoint)

    def transcribe(self, audio_url, audio, duration, checkpoint, phase):
        phase('ASR_SUBMITTING')
        try:
            reply = self._api(
                'POST',
                ASR_PATH,
                checkpoint,
                {
                    'model': self.model_version,
                    'input': {'file_urls': [audio_url]},
                    'parameters': {'channel_id': [0]},
                },
                temporary_audio=True,
            )
        except ProviderStatus as error:
            if error.definitive:
                phase('FINISHED')
            raise
        output = reply.get('output')
        if not isinstance(output, dict):
            raise AdapterError('invalid_response')
        job = _identifier(output.get('task_id'))
        phase('ASR_WAITING', job)
        endpoint = '/api/v1/tasks/' + job
        status = output.get('task_status')
        consecutive_transient = 0
        try:
            while True:
                try:
                    reply = self._api('GET', endpoint, checkpoint)
                except AdapterError as error:
                    transient = isinstance(error, RequestTransportTimeout) or (
                        error.kind == 'unavailable' and not getattr(error, 'definitive', False)
                    )
                    if not transient:
                        raise
                    consecutive_transient += 1
                    checkpoint()
                    if consecutive_transient >= 3:
                        raise
                    time.sleep(1)
                    continue
                consecutive_transient = 0
                output = reply.get('output')
                if not isinstance(output, dict) or output.get('task_id') != job:
                    raise AdapterError('invalid_response')
                status = output.get('task_status')
                if status not in ('PENDING', 'RUNNING'):
                    break
                time.sleep(1)
            if status == 'FAILED' and _asr_has_no_words(reply, output):
                phase('ASR_COMPLETE')
                return ()
            if status in ('FAILED', 'CANCELED', 'CANCELLED'):
                phase('FINISHED')
                raise AdapterError('unavailable')
            if status != 'SUCCEEDED':
                raise AdapterError('invalid_response')
            phase('ASR_COMPLETE')
            results = output.get('results')
            if (
                not isinstance(results, list)
                or len(results) != 1
                or not isinstance(results[0], dict)
                or results[0].get('subtask_status') != 'SUCCEEDED'
            ):
                raise AdapterError('invalid_response')
            host, path = result_location(results[0].get('transcription_url'), asr_model=self.model_version)
            document = http_transport.json_request(host, 'GET', path, {}, None, checkpoint)
            return _transcript(document, audio, duration)
        except Exception:
            if status == 'PENDING' and maintenance.ready():
                try:
                    self._api('POST', endpoint + '/cancel', maintenance.ensure_open)
                except Exception:
                    pass
            raise


def _make_dashscope_factory(model_id: str) -> Callable[[str], AsrAdapter]:
    return lambda api_key: DashScopeFileTransAsrAdapter(api_key, model_version=model_id)


ASR_REGISTRY: dict[str, AsrModelSpec] = {
    model_id: AsrModelSpec(
        id=model_id,
        display_name=display_name,
        enabled=lambda: True,
        adapter_factory=_make_dashscope_factory(model_id),
        is_default=is_default,
    )
    for model_id, display_name, is_default in PREDEFINED_ASR_MODELS
}


def register_asr_model(spec: AsrModelSpec) -> None:
    """Register an ASR model adapter specification for API, config, and worker routing."""
    if not isinstance(spec.id, str) or not ASR_MODEL_ID_PATTERN.fullmatch(spec.id):
        raise ValueError(f'Invalid ASR model ID: {spec.id!r}')
    ASR_REGISTRY[spec.id] = spec


def default_asr_model_id() -> str:
    """Return the configured default ASR model ID (env ASR_MODEL or DEFAULT_ASR_MODEL)."""
    env_model = os.getenv('ASR_MODEL', '').strip()
    if env_model and ASR_MODEL_ID_PATTERN.fullmatch(env_model):
        return env_model
    for spec in ASR_REGISTRY.values():
        if spec.is_default:
            return spec.id
    return DEFAULT_ASR_MODEL


def available_asr_models() -> list[str]:
    """Return enabled ASR model IDs with the default model first."""
    default_id = default_asr_model_id()
    raw_env = os.getenv('AVAILABLE_ASR_MODELS', '').strip()
    if raw_env:
        parsed = []
        for token in raw_env.split(','):
            item = token.strip()
            if item and ASR_MODEL_ID_PATTERN.fullmatch(item) and item not in parsed:
                parsed.append(item)
        if parsed:
            if default_id in parsed:
                parsed.remove(default_id)
                parsed.insert(0, default_id)
            else:
                parsed.insert(0, default_id)
            return parsed

    ordered: list[str] = []
    if default_id in ASR_REGISTRY and ASR_REGISTRY[default_id].enabled():
        ordered.append(default_id)
    elif default_id not in ASR_REGISTRY:
        ordered.append(default_id)
    for model_id, spec in ASR_REGISTRY.items():
        if model_id != default_id and spec.enabled():
            ordered.append(model_id)
    return ordered


def validate_asr_choice(choice: str | None) -> str:
    from app.media import InputError

    if choice is None or not str(choice).strip():
        return default_asr_model_id()
    cleaned = str(choice).strip()
    if cleaned not in available_asr_models():
        raise InputError('INVALID_ASR_MODEL', '不支持所选语音转写模型。', 422)
    return cleaned


def build_asr_adapter(model_id: str | None, api_key: str) -> AsrAdapter:
    """Instantiate an ASR adapter for the requested model ID."""
    resolved = (model_id or '').strip() or default_asr_model_id()
    spec = ASR_REGISTRY.get(resolved)
    if spec is not None and spec.adapter_factory is not None:
        return spec.adapter_factory(api_key)
    return DashScopeFileTransAsrAdapter(api_key, model_version=resolved)
