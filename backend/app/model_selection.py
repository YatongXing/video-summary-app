"""Unified processing model registry and environment gating."""
from dataclasses import dataclass
import os
import re
from typing import Callable

from app.dashscope_transport import DASHSCOPE_BASE_URL, validate_dashscope_api_key
from app.http_transport import parse_base_url
from app.openai_compat_adapter import MAX_FRAMES, MAX_REQUEST_BYTES

QWEN_MODEL = 'qwen3.8-omni-flash'
QWEN_FLASH_MODEL = 'qwen3.8-flash'
DEEPSEEK_MODEL = 'deepseek-v4.1-flash-1214'
LEGACY_DEEPSEEK_MODEL = 'deepseek-v4.1-flash'
MODEL_ID_PATTERN = re.compile(r'^[A-Za-z0-9_.:-]{1,128}$')


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    enabled: Callable[[], bool]
    adapter_factory: Callable[[], object] | None = None
    is_default: bool = False
    base_url: str | Callable[[], str] = DASHSCOPE_BASE_URL
    api_key_env: str = 'DASHSCOPE_API_KEY'
    api_key_validator: Callable[[str], str] | None = None
    model_id_resolver: Callable[[], str] | None = None
    adapter_version: str = 'openai-compat-v1'
    prompt_version: str = 'note-v5'
    policy_version: str = 'evidence-first-track-aac-v1'
    thinking_param: str | None = None
    extra_body: dict | None = None
    supports_vision: bool = True
    supports_visual_facts: bool = True
    max_summary_images: int = MAX_FRAMES
    max_summary_bytes: int = MAX_REQUEST_BYTES
    max_output_tokens: int | None = None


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


def _optional_model_enabled(env_name: str) -> bool:
    raw = os.getenv(env_name, 'false').strip().lower()
    if raw == 'auto':
        if os.getenv('WORKER_PROCESSOR_MODE', '').strip().lower() == 'offline':
            return False
        if os.getenv('MODEL_CALLS_ENABLED', '').strip().lower() == 'false':
            return False
        return has_dashscope_key()
    return raw == 'true'


def deepseek_enabled() -> bool:
    """Return whether DeepSeek summary generation is enabled."""
    return _optional_model_enabled('DEEPSEEK_ENABLED')


def qwen_flash_enabled() -> bool:
    """Return whether Qwen3.8-Flash summary generation is enabled."""
    raw = os.getenv('QWEN_FLASH_ENABLED', 'auto').strip().lower()
    if raw == 'auto':
        if os.getenv('WORKER_PROCESSOR_MODE', '').strip().lower() == 'offline':
            return False
        if os.getenv('MODEL_CALLS_ENABLED', '').strip().lower() == 'false':
            return False
        return has_dashscope_key()
    return raw == 'true'


def dashscope_base_url() -> str:
    """Return the configured DashScope base URL, validated via parse_base_url."""
    raw = os.getenv('DASHSCOPE_BASE_URL', DASHSCOPE_BASE_URL).strip() or DASHSCOPE_BASE_URL
    scheme, host, port, base_path = parse_base_url(raw)
    return f'{scheme}://{host}' + (f':{port}' if port is not None else '') + base_path


def qwen_model_id() -> str:
    """Return the active Qwen Omni model ID (env QWEN_MODEL or default)."""
    env_model = os.getenv('QWEN_MODEL', '').strip()
    if env_model and MODEL_ID_PATTERN.fullmatch(env_model):
        return env_model
    return QWEN_MODEL


def deepseek_model_id() -> str:
    """Return the active DeepSeek model ID (env DEEPSEEK_MODEL or default snapshot)."""
    env_model = os.getenv('DEEPSEEK_MODEL', '').strip()
    if env_model and MODEL_ID_PATTERN.fullmatch(env_model):
        return env_model
    return DEEPSEEK_MODEL


def qwen_flash_model_id() -> str:
    """Return the active Qwen Flash model ID (env QWEN_FLASH_MODEL or default)."""
    env_model = os.getenv('QWEN_FLASH_MODEL', '').strip()
    if env_model and MODEL_ID_PATTERN.fullmatch(env_model):
        return env_model
    return QWEN_FLASH_MODEL


def resolve_model_alias(model_id: str) -> str:
    """Map legacy or base model IDs to their active configured snapshot ID."""
    if model_id == QWEN_MODEL:
        return qwen_model_id()
    if model_id in (LEGACY_DEEPSEEK_MODEL, DEEPSEEK_MODEL):
        return deepseek_model_id()
    if model_id == QWEN_FLASH_MODEL:
        return qwen_flash_model_id()
    return model_id


def _build_openai_compat_adapter(spec: ModelSpec, resolved_model_id: str):
    from app.openai_compat_adapter import OpenAICompatibleModelAdapter

    base_url = spec.base_url() if callable(spec.base_url) else spec.base_url
    api_key = os.getenv(spec.api_key_env, '')
    return OpenAICompatibleModelAdapter(
        api_key,
        model_version=resolved_model_id,
        base_url=base_url,
        adapter_version=spec.adapter_version,
        prompt_version=spec.prompt_version,
        policy_version=spec.policy_version,
        thinking_param=spec.thinking_param,
        extra_body=spec.extra_body,
        supports_vision=spec.supports_vision,
        supports_visual_facts=spec.supports_visual_facts,
        max_summary_images=spec.max_summary_images,
        max_summary_bytes=spec.max_summary_bytes,
        max_output_tokens=spec.max_output_tokens,
        api_key_validator=spec.api_key_validator,
    )


MODEL_REGISTRY: dict[str, ModelSpec] = {
    QWEN_MODEL: ModelSpec(
        id=QWEN_MODEL,
        display_name='Qwen3.8-Omni-Flash',
        enabled=lambda: True,
        is_default=True,
        base_url=dashscope_base_url,
        api_key_env='DASHSCOPE_API_KEY',
        api_key_validator=validate_dashscope_api_key,
        model_id_resolver=qwen_model_id,
        thinking_param='enable_thinking',
    ),
    QWEN_FLASH_MODEL: ModelSpec(
        id=QWEN_FLASH_MODEL,
        display_name='Qwen3.8-Flash',
        enabled=qwen_flash_enabled,
        base_url=dashscope_base_url,
        api_key_env='DASHSCOPE_API_KEY',
        api_key_validator=validate_dashscope_api_key,
        model_id_resolver=qwen_flash_model_id,
        thinking_param='enable_thinking',
    ),
    DEEPSEEK_MODEL: ModelSpec(
        id=DEEPSEEK_MODEL,
        display_name='DeepSeek-V4.1-Flash-1214',
        enabled=deepseek_enabled,
        base_url=dashscope_base_url,
        api_key_env='DASHSCOPE_API_KEY',
        api_key_validator=validate_dashscope_api_key,
        model_id_resolver=deepseek_model_id,
        thinking_param='enable_thinking',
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
    ordered: list[str] = []
    if default_id in MODEL_REGISTRY and MODEL_REGISTRY[default_id].enabled():
        ordered.append(resolve_model_alias(default_id))
    for model_id, spec in MODEL_REGISTRY.items():
        if model_id == default_id:
            continue
        effective_id = resolve_model_alias(model_id)
        if spec.enabled() and effective_id not in ordered:
            ordered.append(effective_id)
    return ordered


def _lookup_spec(model_id: str) -> ModelSpec | None:
    if model_id in MODEL_REGISTRY:
        return MODEL_REGISTRY[model_id]
    if model_id == qwen_model_id():
        return MODEL_REGISTRY.get(QWEN_MODEL)
    if model_id == deepseek_model_id() or model_id == LEGACY_DEEPSEEK_MODEL:
        return MODEL_REGISTRY.get(DEEPSEEK_MODEL)
    if model_id == qwen_flash_model_id():
        return MODEL_REGISTRY.get(QWEN_FLASH_MODEL)
    return None


def is_model_enabled(model_id: str) -> bool:
    """Return whether a model ID (or its legacy alias) is registered and currently enabled."""
    spec = _lookup_spec(resolve_model_alias(model_id))
    return bool(spec and spec.enabled())


def build_adapter(model_id: str):
    """Instantiate the adapter for a registered model ID (or its legacy alias)."""
    resolved = resolve_model_alias(model_id)
    spec = _lookup_spec(resolved)
    if spec is None:
        raise ValueError(f'No adapter registered for model {model_id!r}')
    if spec.adapter_factory is not None:
        return spec.adapter_factory()
    effective_id = spec.model_id_resolver() if spec.model_id_resolver is not None else resolved
    return _build_openai_compat_adapter(spec, effective_id)


def validate_choice(choice: str | None) -> str:
    from app.media import InputError

    if choice is None:
        return default_model_id()
    if choice == LEGACY_DEEPSEEK_MODEL:
        choice = deepseek_model_id()
    spec = _lookup_spec(choice)
    if spec is None:
        raise InputError('INVALID_MODEL', '不支持所选处理模型。', 422)
    if not spec.enabled():
        raise InputError('MODEL_DISABLED', '所选处理模型暂未启用。请刷新后重新选择。', 409)
    return choice
