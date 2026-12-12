"""The application supports two pinned processing model IDs."""
import os

QWEN_MODEL = 'qwen3.8-omni-flash'
DEEPSEEK_MODEL = 'deepseek-v4.1-flash'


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


def validate_choice(choice: str | None) -> str:
    from app.media import InputError

    if choice is None:
        return QWEN_MODEL
    if choice not in (QWEN_MODEL, DEEPSEEK_MODEL):
        raise InputError('INVALID_MODEL', '不支持所选处理模型。', 422)
    if choice == DEEPSEEK_MODEL and not deepseek_enabled():
        raise InputError('MODEL_DISABLED', '所选处理模型暂未启用。请刷新后重新选择。', 409)
    return choice
