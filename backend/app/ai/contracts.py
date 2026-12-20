"""Provider-neutral evidence and model response contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import math
import re
from typing import BinaryIO, Callable, Protocol


@dataclass(frozen=True)
class VisualEvidence:
    timestamp_seconds: float
    data: bytes = field(repr=False)
    media_type: str = "image/jpeg"
    track_index: int = 0
    sampled_seconds: tuple[float, ...] = ()


@dataclass(frozen=True)
class AudioEvidence:
    start_seconds: float
    end_seconds: float
    open_stream: Callable[[], BinaryIO] = field(repr=False)
    track_index: int = 0
    media_type: str = "audio/wav"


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
    prompt_version: str = "note-v5"
    language: str = "zh"
    note_style: str = "detailed"
    extra_prompt: str = ""
    timeout_seconds: float = 120.0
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
    CATEGORIES = {
        "timeout": "EXTERNAL_TIMEOUT",
        "rate_limit": "EXTERNAL_RATE_LIMIT",
        "unavailable": "EXTERNAL_UNAVAILABLE",
        "input": "USER_INPUT",
        "invalid_response": "INTERNAL",
        "no_speech": "USER_INPUT",
        "output_truncated": "INTERNAL",
        "internal": "INTERNAL",
        "cancelled": "INTERNAL",
        "auth": "EXTERNAL_UNAVAILABLE",
        "evidence_budget": "INTERNAL",
        "visual_too_few": "USER_INPUT",
    }

    def __init__(self, kind: str = "internal", request_id: str | None = None, usage: TokenUsage | None = None, diagnostic_reason: str | None = None):
        self.kind = kind if kind in self.CATEGORIES else "internal"
        self.request_id = request_id
        self.usage = usage or TokenUsage()
        self.failure_category = self.CATEGORIES[self.kind]
        if isinstance(diagnostic_reason, str):
            cleaned = " ".join(diagnostic_reason.replace("\x00", "").split()).strip()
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


def _valid_time(value, duration: float) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value <= duration
    )


def validate_usage(usage: TokenUsage) -> TokenUsage:
    if not isinstance(usage, TokenUsage):
        raise AdapterError("invalid_response")
    for count in (usage.input_tokens, usage.output_tokens, usage.cached_tokens):
        if count is not None and (type(count) is not int or not 0 <= count <= 9223372036854775807):
            raise AdapterError("invalid_response")
    cost = usage.estimated_cost
    if cost is not None and (not isinstance(cost, Decimal) or not cost.is_finite() or cost < 0):
        raise AdapterError("invalid_response")
    if usage.currency is not None and (not isinstance(usage.currency, str) or not re.fullmatch("[A-Z]{3}", usage.currency)):
        raise AdapterError("invalid_response")
    if cost is not None and usage.currency is None:
        raise AdapterError("invalid_response")
    return usage


def validate_response(response: ModelResponse, duration: float) -> ModelResponse:
    if not isinstance(duration, (int, float)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
        raise AdapterError("invalid_response")
    if not isinstance(response, ModelResponse) or not isinstance(response.candidate, dict):
        raise AdapterError("invalid_response")
    for identifier in (response.request_id, response.model_version, response.adapter_version):
        if not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", identifier):
            raise AdapterError("invalid_response")
    validate_usage(response.usage)
    if not isinstance(response.observations, (tuple, list)):
        raise AdapterError("invalid_response")
    for obs in response.observations:
        if not isinstance(obs, Observation) or obs.modality not in ("audio", "visual") or not _valid_time(obs.timestamp_seconds, duration):
            raise AdapterError("invalid_response")
        if not isinstance(obs.description, str) or not 0 < len(obs.description) <= 4096:
            raise AdapterError("invalid_response")
        if obs.track_index is not None and (type(obs.track_index) is not int or obs.track_index < 0):
            raise AdapterError("invalid_response")
    return response
