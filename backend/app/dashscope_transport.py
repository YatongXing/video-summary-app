"""DashScope / Qianwen-specific endpoint constants and API key validation."""

import re

DASHSCOPE_HOST = "maas.qianwenaiapi.com"
DASHSCOPE_BASE_URL = f"https://{DASHSCOPE_HOST}/compatible-mode/v1"
CHAT_COMPLETIONS_PATH = "/compatible-mode/v1/chat/completions"


def validate_dashscope_api_key(api_key: str) -> str:
    """Validate that a pay-as-you-go Qianwen/DashScope API key was supplied."""
    key = api_key.strip() if isinstance(api_key, str) else ""
    prefix = "sk-ws-" if key.startswith("sk-ws-") else "sk-"
    if (
        key.startswith("sk-sp-")
        or not key.startswith(prefix)
        or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", key[len(prefix):])
    ):
        raise ValueError("A Qianwen pay-as-you-go API key is required")
    return key
