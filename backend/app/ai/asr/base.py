"""ASR adapter protocol, model spec, and registry."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable, Protocol

from app.ai.contracts import TranscriptSegment
from app.core.config import get_settings
from app.core.errors import InputError

DEFAULT_ASR_MODEL = "qwen-audio-3.1-asr-flash-filetrans"
ASR_SECONDS = 600
ASR_MODEL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")

PREDEFINED_ASR_MODELS = (
    ("qwen-audio-3.1-asr-flash-filetrans", "Qwen-Audio-3.1-ASR", True),
    ("qwen-audio-3.0-asr-flash-filetrans", "Qwen-Audio-3.0-ASR", False),
    ("fun-asr", "Fun-ASR", False),
    ("fun-asr-flash-2026-06-15", "Fun-ASR-Flash", False),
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


ASR_REGISTRY: dict[str, AsrModelSpec] = {}
_INITIALIZED = False


def _ensure_defaults() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    _INITIALIZED = True
    from app.ai.asr.dashscope import DashScopeFileTransAsrAdapter

    for model_id, display_name, is_default in PREDEFINED_ASR_MODELS:
        if model_id not in ASR_REGISTRY:
            ASR_REGISTRY[model_id] = AsrModelSpec(
                id=model_id,
                display_name=display_name,
                enabled=lambda: True,
                adapter_factory=lambda api_key, mid=model_id: DashScopeFileTransAsrAdapter(api_key, model_version=mid),
                is_default=is_default,
            )


def register_asr_model(spec: AsrModelSpec) -> None:
    if not isinstance(spec.id, str) or not ASR_MODEL_ID_PATTERN.fullmatch(spec.id):
        raise ValueError(f"Invalid ASR model ID: {spec.id!r}")
    ASR_REGISTRY[spec.id] = spec


def default_asr_model_id() -> str:
    _ensure_defaults()
    env_model = get_settings().asr_model
    if env_model and ASR_MODEL_ID_PATTERN.fullmatch(env_model):
        return env_model
    for spec in ASR_REGISTRY.values():
        if spec.is_default:
            return spec.id
    return DEFAULT_ASR_MODEL


def available_asr_models() -> list[str]:
    _ensure_defaults()
    default_id = default_asr_model_id()
    raw_env = get_settings().available_asr_models_raw
    if raw_env:
        parsed: list[str] = []
        for token in raw_env.split(","):
            item = token.strip()
            if item and ASR_MODEL_ID_PATTERN.fullmatch(item) and item not in parsed:
                parsed.append(item)
        if parsed:
            if default_id in parsed:
                parsed.remove(default_id)
            parsed.insert(0, default_id)
            return parsed

    ordered: list[str] = []
    if (default_id in ASR_REGISTRY and ASR_REGISTRY[default_id].enabled()) or default_id not in ASR_REGISTRY:
        ordered.append(default_id)
    for model_id, spec in ASR_REGISTRY.items():
        if model_id != default_id and spec.enabled():
            ordered.append(model_id)
    return ordered


def validate_asr_choice(choice: str | None) -> str:
    if choice is None or not str(choice).strip():
        return default_asr_model_id()
    cleaned = str(choice).strip()
    if cleaned not in available_asr_models():
        raise InputError("INVALID_ASR_MODEL", "不支持所选语音转写模型。", 422)
    return cleaned


def build_asr_adapter(model_id: str | None, api_key: str) -> AsrAdapter:
    _ensure_defaults()
    from app.ai.asr.dashscope import DashScopeFileTransAsrAdapter

    resolved = (model_id or "").strip() or default_asr_model_id()
    spec = ASR_REGISTRY.get(resolved)
    if spec is not None and spec.adapter_factory is not None:
        return spec.adapter_factory(api_key)
    return DashScopeFileTransAsrAdapter(api_key, model_version=resolved)
