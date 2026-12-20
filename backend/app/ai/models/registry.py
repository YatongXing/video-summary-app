"""Unified processing model registry and environment gating."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from app.ai.http_transport import parse_base_url
from app.ai.models.openai_compat import (
    DASHSCOPE_BASE_URL,
    MAX_FRAMES,
    MAX_REQUEST_BYTES,
    OpenAICompatibleModelAdapter,
    validate_dashscope_api_key,
)
from app.core.config import get_settings
from app.core.errors import InputError

QWEN_MODEL = "qwen3.8-omni-flash"
QWEN_FLASH_MODEL = "qwen3.8-flash"
DEEPSEEK_MODEL = "deepseek-v4.1-flash-1214"
LEGACY_DEEPSEEK_MODEL = "deepseek-v4.1-flash"
MODEL_ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:/-]{1,128}$")


@dataclass(frozen=True)
class ModelSpec:
    id: str
    display_name: str
    enabled: Callable[[], bool]
    adapter_factory: Callable[[], object] | None = None
    is_default: bool = False
    base_url: str | Callable[[], str] = DASHSCOPE_BASE_URL
    api_key_validator: Callable[[str], str] | None = None
    model_id_resolver: Callable[[], str] | None = None
    adapter_version: str = "openai-compat-v1"
    prompt_version: str = "note-v5"
    policy_version: str = "unified-evidence-v1"
    thinking_param: str | None = None
    extra_body: dict | None = None
    supports_vision: bool = True
    supports_visual_facts: bool = True
    max_summary_images: int = MAX_FRAMES
    max_summary_bytes: int = MAX_REQUEST_BYTES
    max_output_tokens: int | None = None


def has_dashscope_key() -> bool:
    settings = get_settings()
    return bool(settings.dashscope_api_key) or settings.dashscope_api_key_configured


def model_calls_enabled() -> bool:
    settings = get_settings()
    raw = settings.model_calls_enabled_raw
    if raw == "auto":
        return has_dashscope_key()
    return raw == "true"


def _optional_model_enabled(raw: str) -> bool:
    settings = get_settings()
    if raw == "auto":
        if settings.worker_processor_mode == "offline":
            return False
        if settings.model_calls_enabled_raw == "false":
            return False
        return has_dashscope_key()
    return raw == "true"


def deepseek_enabled() -> bool:
    return _optional_model_enabled(get_settings().deepseek_enabled_raw)


def qwen_flash_enabled() -> bool:
    return _optional_model_enabled(get_settings().qwen_flash_enabled_raw)


def dashscope_base_url() -> str:
    raw = get_settings().dashscope_base_url
    scheme, host, port, base_path = parse_base_url(raw)
    return f"{scheme}://{host}" + (f":{port}" if port is not None else "") + base_path


def qwen_model_id() -> str:
    candidate = get_settings().qwen_model
    return candidate if MODEL_ID_PATTERN.fullmatch(candidate) else QWEN_MODEL


def deepseek_model_id() -> str:
    candidate = get_settings().deepseek_model
    return candidate if MODEL_ID_PATTERN.fullmatch(candidate) else DEEPSEEK_MODEL


def qwen_flash_model_id() -> str:
    candidate = get_settings().qwen_flash_model
    return candidate if MODEL_ID_PATTERN.fullmatch(candidate) else QWEN_FLASH_MODEL


def resolve_model_alias(model_id: str) -> str:
    if model_id == QWEN_MODEL:
        return qwen_model_id()
    if model_id in (LEGACY_DEEPSEEK_MODEL, DEEPSEEK_MODEL):
        return deepseek_model_id()
    if model_id == QWEN_FLASH_MODEL:
        return qwen_flash_model_id()
    return model_id


def _build_openai_compat(spec: ModelSpec, resolved_id: str):
    settings = get_settings()
    base_url = spec.base_url() if callable(spec.base_url) else spec.base_url
    return OpenAICompatibleModelAdapter(
        settings.dashscope_api_key,
        model_version=resolved_id,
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
        display_name="Qwen3.8-Omni-Flash",
        enabled=lambda: True,
        is_default=True,
        base_url=dashscope_base_url,
        api_key_validator=validate_dashscope_api_key,
        model_id_resolver=qwen_model_id,
        thinking_param="enable_thinking",
    ),
    QWEN_FLASH_MODEL: ModelSpec(
        id=QWEN_FLASH_MODEL,
        display_name="Qwen3.8-Flash",
        enabled=qwen_flash_enabled,
        base_url=dashscope_base_url,
        api_key_validator=validate_dashscope_api_key,
        model_id_resolver=qwen_flash_model_id,
        thinking_param="enable_thinking",
    ),
    DEEPSEEK_MODEL: ModelSpec(
        id=DEEPSEEK_MODEL,
        display_name="DeepSeek-V4.1-Flash-1214",
        enabled=deepseek_enabled,
        base_url=dashscope_base_url,
        api_key_validator=validate_dashscope_api_key,
        model_id_resolver=deepseek_model_id,
        thinking_param="enable_thinking",
    ),
}


def register_model(spec: ModelSpec) -> None:
    if not isinstance(spec.id, str) or not MODEL_ID_PATTERN.fullmatch(spec.id):
        raise ValueError(f"Invalid model ID: {spec.id!r}")
    MODEL_REGISTRY[spec.id] = spec


def default_model_id() -> str:
    for spec in MODEL_REGISTRY.values():
        if spec.is_default:
            return spec.id
    return QWEN_MODEL


def available_models() -> list[str]:
    default_id = default_model_id()
    ordered: list[str] = []
    if default_id in MODEL_REGISTRY and MODEL_REGISTRY[default_id].enabled():
        ordered.append(resolve_model_alias(default_id))
    for model_id, spec in MODEL_REGISTRY.items():
        if model_id == default_id:
            continue
        effective = resolve_model_alias(model_id)
        if spec.enabled() and effective not in ordered:
            ordered.append(effective)
    return ordered


def _lookup_spec(model_id: str) -> ModelSpec | None:
    if model_id in MODEL_REGISTRY:
        return MODEL_REGISTRY[model_id]
    if model_id == qwen_model_id():
        return MODEL_REGISTRY.get(QWEN_MODEL)
    if model_id in (deepseek_model_id(), LEGACY_DEEPSEEK_MODEL):
        return MODEL_REGISTRY.get(DEEPSEEK_MODEL)
    if model_id == qwen_flash_model_id():
        return MODEL_REGISTRY.get(QWEN_FLASH_MODEL)
    return None


def is_model_enabled(model_id: str) -> bool:
    spec = _lookup_spec(resolve_model_alias(model_id))
    return bool(spec and spec.enabled())


def build_adapter(model_id: str):
    resolved = resolve_model_alias(model_id)
    spec = _lookup_spec(resolved)
    if spec is None:
        raise ValueError(f"No adapter registered for model {model_id!r}")
    if spec.adapter_factory is not None:
        return spec.adapter_factory()
    effective = spec.model_id_resolver() if spec.model_id_resolver is not None else resolved
    return _build_openai_compat(spec, effective)


def validate_choice(choice: str | None) -> str:
    if choice is None or not str(choice).strip():
        return default_model_id()
    cleaned = str(choice).strip()
    if cleaned == LEGACY_DEEPSEEK_MODEL:
        cleaned = deepseek_model_id()
    spec = _lookup_spec(cleaned)
    if spec is None:
        raise InputError("INVALID_MODEL", "不支持所选处理模型。", 422)
    if not spec.enabled():
        raise InputError("MODEL_DISABLED", "所选处理模型暂未启用。请刷新后重新选择。", 409)
    return cleaned
