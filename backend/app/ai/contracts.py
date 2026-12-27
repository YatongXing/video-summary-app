"""Provider-neutral evidence and model response contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Callable, Protocol

MODEL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


@dataclass(frozen=True)
class VisualEvidence:
    timestamp_seconds: float
    data: bytes = field(repr=False)
    media_type: str = "image/jpeg"
    track_index: int = 0
    sampled_seconds: tuple[float, ...] = ()


@dataclass(frozen=True)
class TranscriptSegment:
    start_seconds: float
    end_seconds: float
    text: str = field(repr=False)


@dataclass(frozen=True)
class ModelRequest:
    duration_seconds: float
    frames: tuple[VisualEvidence, ...]
    limitations: tuple[str, ...] = ()
    language: str = "zh"
    note_style: str = "detailed"
    extra_prompt: str = ""
    timeout_seconds: float = 120.0
    task_id: str | None = None
    transcript: tuple[TranscriptSegment, ...] = field(default=(), repr=False)
    batch_summaries: tuple[dict, ...] = field(default=(), repr=False)
    visual_facts_only: bool = False


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None


@dataclass(frozen=True)
class ModelResponse:
    candidate: dict
    request_id: str
    usage: TokenUsage
    model_version: str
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

    def __init__(
        self,
        kind: str = "internal",
        request_id: str | None = None,
        usage: TokenUsage | None = None,
        diagnostic_reason: str | None = None,
    ):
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

    def analyze(
        self,
        request: ModelRequest,
        checkpoint: Callable[[], bool] | None = None,
        phase: Callable[..., None] | None = None,
        *,
        deadline: float | None = None,
    ) -> ModelResponse: ...


def validate_usage(usage: TokenUsage) -> TokenUsage:
    if not isinstance(usage, TokenUsage):
        raise AdapterError("invalid_response")
    for count in (usage.input_tokens, usage.output_tokens, usage.cached_tokens):
        if count is not None and (type(count) is not int or not 0 <= count <= 9223372036854775807):
            raise AdapterError("invalid_response")
    return usage


def validate_response(response: ModelResponse, duration: float) -> ModelResponse:
    if not isinstance(duration, (int, float)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
        raise AdapterError("invalid_response")
    if not isinstance(response, ModelResponse) or not isinstance(response.candidate, dict):
        raise AdapterError("invalid_response")
    if (
        not isinstance(response.request_id, str)
        or not response.request_id.strip()
        or len(response.request_id) > 128
        or any(not ch.isprintable() for ch in response.request_id)
    ):
        raise AdapterError("invalid_response")
    if not isinstance(response.model_version, str) or not MODEL_ID_PATTERN.fullmatch(response.model_version):
        raise AdapterError("invalid_response")
    validate_usage(response.usage)
    return response
