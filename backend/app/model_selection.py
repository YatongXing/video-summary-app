"""Unified processing model registry and environment gating."""
from dataclasses import dataclass
import os
import re
from typing import Callable

QWEN_MODEL = 'qwen3.8-omni-flash'
DEEPSEEK_MODEL = 'deepseek-v4.1-flash'
MODEL_ID_PATTERN = re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    enabled: Callable[[], bool]
    adapter_factory: Callable[[], object] | None = None
    is_default: bool = False


def has_dashscope_key() -> bool:
    """Return whether a DashScope API key is configured for the service."""
    return bool(os.getenv('DASHSCOPE_API_KEY', '').strip()) or (
        os.getenv('DASHSCOPE_API_KEY_CONFIGURED', '').strip().lower() == 'true'
    )


def model_calls_enabled() -> bool:
    """Return whether external model calls are enabled (explicit or auto)."""
    raw = os.getenv('MODEL_CALLS_ENABLED', 'false').strip().lower()
    if raw == 'auto':
        return has_dashscope_key()
    return raw == 'true'


def deepseek_enabled() -> bool:
    """Return whether DeepSeek summary generation is enabled."""
    raw = os.getenv('DEEPSEEK_ENABLED', 'false').strip().lower()
    if raw == 'auto':
        if os.getenv('WORKER_PROCESSOR_MODE', '').strip().lower() == 'offline':
            return False
        if os.getenv('MODEL_CALLS_ENABLED', '').strip().lower() == 'false':
            return False
        return has_dashscope_key()
    return raw == 'true'


def _build_qwen_adapter():
    from app.qwen_adapter import QwenModelAdapter

    return QwenModelAdapter.from_environment()


def _build_deepseek_adapter():
    from app.deepseek_adapter import DeepSeekModelAdapter

    return DeepSeekModelAdapter(os.getenv('DASHSCOPE_API_KEY', '').strip())


MODEL_REGISTRY: dict[str, ModelSpec] = {
    QWEN_MODEL: ModelSpec(
        id=QWEN_MODEL,
        display_name='Qwen3.8-Omni-Flash',
        enabled=lambda: True,
        adapter_factory=_build_qwen_adapter,
        is_default=True,
    ),
    DEEPSEEK_MODEL: ModelSpec(
        id=DEEPSEEK_MODEL,
        display_name='DeepSeek-V4.1-Flash',
        enabled=deepseek_enabled,
        adapter_factory=_build_deepseek_adapter,
    ),
}


def register_model(spec: ModelSpec) -> None:
    """Register a processing model specification for API, config, and worker routing."""
    if not isinstance(spec.id, str) or not MODEL_ID_PATTERN.fullmatch(spec.id):
        raise ValueError(f'Invalid model ID: {spec.id!r}')
    MODEL_REGISTRY[spec.id] = spec


def default_model_id() -> str:
    """Return the registered default model ID."""
    for spec in MODEL_REGISTRY.values():
        if spec.is_default:
            return spec.id
    return QWEN_MODEL


def available_models() -> list[str]:
    """Return enabled registered model IDs with the default model first."""
    default_id = default_model_id()
    ordered = [default_id] if default_id in MODEL_REGISTRY and MODEL_REGISTRY[default_id].enabled() else []
    for model_id, spec in MODEL_REGISTRY.items():
        if model_id != default_id and spec.enabled():
            ordered.append(model_id)
    return ordered


def is_model_enabled(model_id: str) -> bool:
    """Return whether a model ID is registered and currently enabled."""
    spec = MODEL_REGISTRY.get(model_id)
    return bool(spec and spec.enabled())


def build_adapter(model_id: str):
    """Instantiate the adapter for a registered model ID."""
    spec = MODEL_REGISTRY.get(model_id)
    if spec is None or spec.adapter_factory is None:
        raise ValueError(f'No adapter factory registered for model {model_id!r}')
    return spec.adapter_factory()


def validate_choice(choice: str | None) -> str:
    from app.media import InputError

    if choice is None:
        return default_model_id()
    spec = MODEL_REGISTRY.get(choice)
    if spec is None:
        raise InputError('INVALID_MODEL', '不支持所选处理模型。', 422)
    if not spec.enabled():
        raise InputError('MODEL_DISABLED', '所选处理模型暂未启用。请刷新后重新选择。', 409)
    return choice
