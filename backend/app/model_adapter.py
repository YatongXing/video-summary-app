"""Provider-neutral evidence contract. No provider SDK, credentials or network I/O."""
from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import math
import re
import time
from typing import BinaryIO, Callable, Protocol

@dataclass(frozen=True)
class VisualEvidence:
    timestamp_seconds: float
    data: bytes = field(repr=False)
    media_type: str = 'image/jpeg'
    track_index: int = 0
    sampled_seconds: tuple[int, ...] = ()

@dataclass(frozen=True)
class AudioEvidence:
    start_seconds: float
    end_seconds: float
    open_stream: Callable[[], BinaryIO] = field(repr=False)
    track_index: int = 0
    media_type: str = 'audio/wav'

@dataclass(frozen=True)
class TranscriptSegment:
    start_seconds: float
    end_seconds: float
    text: str = field(repr=False)


@dataclass(frozen=True)
class ModelRequest:
    duration_seconds: float
    frames: tuple[VisualEvidence, ...]
    audio_tracks: tuple[AudioEvidence, ...] = ()
    limitations: tuple[str, ...] = ()
    prompt_version: str = 'summary-v1'
    language: str = 'zh'
    note_style: str = 'detailed'
    extra_prompt: str = ''
    timeout_seconds: float = 120
    open_video: Callable[[], BinaryIO] | None = field(default=None, repr=False)
    task_id: str | None = None
    transcript: tuple[TranscriptSegment, ...] = field(default=(), repr=False)

    batch_summaries: tuple[dict, ...] = field(default=(), repr=False)
    visual_facts_only: bool = False

    @property
    def audio(self):
        return self.audio_tracks[0] if self.audio_tracks else None

@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    estimated_cost: Decimal | None = None
    currency: str | None = None

@dataclass(frozen=True)
class Observation:
    modality: str
    timestamp_seconds: float
    description: str
    track_index: int = 0

@dataclass(frozen=True)
class ModelResponse:
    candidate: dict
    observations: tuple[Observation, ...]
    request_id: str
    usage: TokenUsage
    model_version: str
    adapter_version: str
    localized_candidates: dict | None = None
    visual_facts: tuple[dict, ...] | None = field(default=None, repr=False)
    subtitles: tuple[TranscriptSegment, ...] = field(default=(), repr=False)

class AdapterError(Exception):
    CATEGORIES = {'timeout':'EXTERNAL_TIMEOUT', 'rate_limit':'EXTERNAL_RATE_LIMIT',
                  'unavailable':'EXTERNAL_UNAVAILABLE', 'input':'USER_INPUT',
                  'invalid_response':'INTERNAL', 'no_speech':'USER_INPUT', 'output_truncated':'INTERNAL', 'internal':'INTERNAL', 'cancelled':'INTERNAL',
                  'inline_video_too_large':'USER_INPUT', 'temp_upload_too_large':'USER_INPUT',
                  'auth':'EXTERNAL_UNAVAILABLE',
                  'cloud_transfer':'EXTERNAL_UNAVAILABLE', 'evidence_budget':'INTERNAL',
                  'workspace_space':'INTERNAL', 'visual_too_few':'USER_INPUT', 'visual_media':'USER_INPUT'}
    def __init__(self, kind='internal', request_id=None, usage=None, diagnostic_reason=None):
        self.kind = kind if kind in self.CATEGORIES else 'internal'
        self.request_id = request_id
        self.usage = usage or TokenUsage()
        self.failure_category = self.CATEGORIES[self.kind]
        if isinstance(diagnostic_reason, str):
            cleaned = ' '.join(diagnostic_reason.replace('\x00', '').split()).strip()
            self.diagnostic_reason = cleaned[:512] or None
        else:
            self.diagnostic_reason = None
        super().__init__(self.kind)

class ModelAdapter(Protocol):
    model_version: str
    adapter_version: str
    prompt_version: str
    policy_version: str
    uses_evidence_pipeline: bool
    def analyze(
        self,
        request: ModelRequest,
        checkpoint: Callable[[], bool] | None = None,
        phase: Callable[..., None] | None = None,
        *,
        deadline: float | None = None,
    ) -> ModelResponse: ...

def _time(value, duration):
    return isinstance(value, (int,float)) and not isinstance(value,bool) and math.isfinite(value) and 0 <= value <= duration

def validate_usage(usage):
    if not isinstance(usage,TokenUsage):raise AdapterError('invalid_response')
    for count in (usage.input_tokens,usage.output_tokens,usage.cached_tokens):
        if count is not None and (type(count) is not int or not 0<=count<=9223372036854775807):raise AdapterError('invalid_response')
    cost=usage.estimated_cost
    if cost is not None and (not isinstance(cost,Decimal) or not cost.is_finite() or cost<0):raise AdapterError('invalid_response')
    if usage.currency is not None and (not isinstance(usage.currency,str) or not re.fullmatch('[A-Z]{3}',usage.currency)):raise AdapterError('invalid_response')
    if cost is not None and usage.currency is None:raise AdapterError('invalid_response')
    return usage

def validate_response(response: ModelResponse, duration: float):
    if not isinstance(duration,(int,float)) or isinstance(duration,bool) or not math.isfinite(duration) or duration<=0:raise AdapterError('invalid_response')
    if not isinstance(response,ModelResponse) or not isinstance(response.candidate,dict):raise AdapterError('invalid_response')
    for identifier in (response.request_id,response.model_version,response.adapter_version):
        if not isinstance(identifier,str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',identifier):raise AdapterError('invalid_response')
    validate_usage(response.usage)
    if not isinstance(response.observations,(tuple,list)):raise AdapterError('invalid_response')
    for observation in response.observations:
        if not isinstance(observation,Observation) or observation.modality not in ('audio','visual') or not _time(observation.timestamp_seconds,duration):raise AdapterError('invalid_response')
        if not isinstance(observation.description,str) or not 0<len(observation.description)<=4096:raise AdapterError('invalid_response')
        if observation.track_index is not None and (type(observation.track_index) is not int or observation.track_index<0):raise AdapterError('invalid_response')
    if 'key_events' in response.candidate:
        events = response.candidate.get('key_events', [])
        if not isinstance(events, list):
            raise AdapterError('invalid_response')
        previous = -1
        for event in events:
            if not isinstance(event, dict) or not _time(event.get('timestamp_seconds'), duration) or event['timestamp_seconds'] < previous:
                raise AdapterError('invalid_response')
            previous = event['timestamp_seconds']
    return response

class FakeModelAdapter:
    """Explicit offline test double; synthetic content says nothing about model quality."""
    model_version='offline-fake-v1'
    adapter_version='evidence-adapter-v1'
    prompt_version='summary-v1'
    policy_version='offline-evidence-v1'
    uses_evidence_pipeline=False
    def __init__(self,error_kind=None): self.error_kind=error_kind
    def analyze(self,request,checkpoint=None,phase=None,*,deadline=None):
        if not isinstance(request,ModelRequest) or not _time(request.duration_seconds,7200) or request.duration_seconds<=0 or not request.frames or request.language not in ('zh','en'):
            raise AdapterError('input')
        if not math.isfinite(request.timeout_seconds) or request.timeout_seconds<=0: raise AdapterError('input')
        hasher=hashlib.sha256(); observations=[]; previous=-1
        if deadline is None:
            deadline=time.monotonic()+request.timeout_seconds
        def check():
            if time.monotonic()>deadline:raise AdapterError('timeout')
            if checkpoint is not None and checkpoint() is False: raise AdapterError('cancelled')
        for frame in request.frames:
            check()
            if not _time(frame.timestamp_seconds,request.duration_seconds) or frame.timestamp_seconds<previous or not frame.data: raise AdapterError('input')
            previous=frame.timestamp_seconds;hasher.update(frame.data)
        seen=set()
        for frame in request.frames:
            if frame.track_index not in seen:
                observations.append(Observation('visual',frame.timestamp_seconds,'OFFLINE TEST: visual evidence supplied',frame.track_index));seen.add(frame.track_index)
        for track in request.audio_tracks:
            check()
            if not _time(track.start_seconds,request.duration_seconds) or not _time(track.end_seconds,request.duration_seconds) or track.end_seconds<=track.start_seconds: raise AdapterError('input')
            total=0
            with track.open_stream() as stream:
                while True:
                    check();chunk=stream.read(1024*1024)
                    if not chunk:break
                    hasher.update(chunk);total+=len(chunk)
            if not total:raise AdapterError('input')
            observations.append(Observation('audio',track.start_seconds,'OFFLINE TEST: audio evidence supplied',track.track_index))
        request_id='fake-'+hasher.hexdigest()[:32]
        if self.error_kind:raise AdapterError(self.error_kind,request_id=request_id)
        language=request.language
        note_style=getattr(request,'note_style','detailed') or 'detailed'
        chinese=language=='zh'
        if chinese:
            markdown=(
                '# OFFLINE TEST · 离线测试笔记\n\n'
                '## 1. 证据传递验证\n\n'
                '- **状态**：仅验证证据传递，不代表视频内容理解结果。\n'
                '- **抽样画面**：已传递抽样画面。\n'
                + ('- **音轨信息**：已传递完整音轨。\n\n' if request.audio_tracks else '- **音轨信息**：输入没有可用音轨。\n\n')
                + '## 总结与启示\n\n'
                '- 未调用外部模型；当前结果仅用于离线流程验证。'
            )
        else:
            markdown=(
                '# OFFLINE TEST · Synthetic Video Note\n\n'
                '## 1. Evidence Plumbing Check\n\n'
                '- **Status**: Evidence plumbing only; this is not an interpretation of the video.\n'
                '- **Frames**: Sampled visual evidence was supplied.\n'
                + ('- **Audio**: Complete audio tracks were supplied.\n\n' if request.audio_tracks else '- **Audio**: The input has no usable audio track.\n\n')
                + '## Summary and Takeaways\n\n'
                '- No external model was called; this output verifies offline pipeline flow only.'
            )
        candidate={'language':language,'note_style':note_style,'markdown':markdown}
        return validate_response(ModelResponse(candidate,tuple(observations),request_id,TokenUsage(),self.model_version,self.adapter_version,{language:candidate}),request.duration_seconds)
