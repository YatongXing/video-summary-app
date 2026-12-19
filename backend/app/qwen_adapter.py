"""Qianwen Chat Completions and ASR evidence adapter aligned with DeepSeek."""
import os
import re

from app.dashscope_transport import CHAT_COMPLETIONS_PATH, DASHSCOPE_HOST
from app.deepseek_adapter import DeepSeekModelAdapter

HOST = DASHSCOPE_HOST
PATH = CHAT_COMPLETIONS_PATH
BASE_URL = f'https://{HOST}/compatible-mode/v1'
MODEL = 'qwen3.8-omni-flash'


class QwenModelAdapter(DeepSeekModelAdapter):
    model_version = MODEL
    adapter_version = 'qwen-evidence-v4'
    prompt_version = 'qwen-note-v5'

    def __init__(self, api_key):
        key = api_key.strip()
        prefix = 'sk-ws-' if key.startswith('sk-ws-') else 'sk-'
        if key.startswith('sk-sp-') or not key.startswith(prefix) or not re.fullmatch(
            r'[A-Za-z0-9._~+/-]+=*', key[len(prefix):]
        ):
            raise ValueError('A Qianwen pay-as-you-go API key is required')
        super().__init__(key)

    @classmethod
    def from_environment(cls):
        if os.getenv('DASHSCOPE_BASE_URL', BASE_URL).rstrip('/') != BASE_URL or os.getenv('QWEN_MODEL', MODEL) != MODEL:
            raise ValueError('Unsupported Qianwen endpoint or model')
        return cls(os.getenv('DASHSCOPE_API_KEY', ''))


class QwenFlashModelAdapter(DeepSeekModelAdapter):
    """Standard multimodal Chat Completions adapter for Qwen3.8-Flash (non-Omni)."""

    model_version = 'qwen3.8-flash'
    adapter_version = 'qwen-flash-evidence-v4'
    prompt_version = 'qwen-note-v5'

    def __init__(self, api_key, *, model_version=None):
        key = api_key.strip()
        prefix = 'sk-ws-' if key.startswith('sk-ws-') else 'sk-'
        if key.startswith('sk-sp-') or not key.startswith(prefix) or not re.fullmatch(
            r'[A-Za-z0-9._~+/-]+=*', key[len(prefix):]
        ):
            raise ValueError('A Qianwen pay-as-you-go API key is required')
        super().__init__(key, model_version=model_version)
