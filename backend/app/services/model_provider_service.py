"""Dynamic model provider management, connectivity probing, and runtime adapter resolution."""

from __future__ import annotations

import io
import json
import logging
import struct
from urllib.parse import urlencode
from uuid import UUID
import wave

from psycopg.types.json import Jsonb

from app.ai import http_transport
from app.ai.asr.base import (
    ASR_MODEL_ID_PATTERN,
    PREDEFINED_ASR_MODELS,
    available_asr_models,
)
from app.ai.asr.dashscope import DashScopeFileTransAsrAdapter
from app.ai.asr.openai_compat import OpenAICompatibleAsrAdapter, encode_multipart_transcription
from app.ai.contracts import AdapterError
from app.ai.http_transport import (
    MAX_RESPONSE_BYTES,
    ProviderStatus,
    encode_json_payload,
    open_connection,
    parse_base_url,
    read_bounded_json,
    validate_outbound_url,
)
from app.ai.models.openai_compat import OpenAICompatibleModelAdapter
from app.ai.models.registry import (
    MODEL_ID_PATTERN,
    available_models,
    dashscope_base_url,
    deepseek_model_id,
    has_dashscope_key,
    model_calls_enabled,
    qwen_flash_model_id,
    qwen_model_id,
)
from app.core import database, secrets
from app.core.config import get_settings
from app.core.errors import AppError, ConflictError, ForbiddenError, InputError, NotFoundError

logger = logging.getLogger(__name__)

BUILTIN_VIDEO_KEY = "builtin_dashscope_video"
BUILTIN_ASR_KEY = "builtin_dashscope_asr"
VALID_CATEGORIES = ("video", "asr")
VALID_PROTOCOLS = ("openai_compat", "dashscope_filetrans")
PROBE_TIMEOUT_SECONDS = 15.0
_ASR_MODEL_KEYWORDS = ("asr", "audio", "whisper", "transcribe", "paraformer", "sensevoice", "stt")


def _filter_asr_models(models: list[str], *, fallback_all: bool = True) -> list[str]:
    """Filter model IDs by common ASR/speech keywords; optionally fall back to all if none match."""
    matched = [m for m in models if any(kw in m.lower() for kw in _ASR_MODEL_KEYWORDS)]
    if matched:
        return matched
    return list(models) if fallback_all else []


def _clean_model_list(values, *, pattern=MODEL_ID_PATTERN) -> list[str]:
    if not isinstance(values, list):
        return []
    out: list[str] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        item = raw.strip()
        if item and pattern.fullmatch(item) and item not in out:
            out.append(item)
    return out


def _pattern_for_category(category: str):
    return ASR_MODEL_ID_PATTERN if category == "asr" else MODEL_ID_PATTERN


def _parse_uuid(value: str | UUID | None, *, field_name: str = "provider_id") -> UUID | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value).strip())
    except (ValueError, TypeError):
        raise InputError("INVALID_PROVIDER_ID", f"{field_name} 无效。", 422) from None


def _make_silent_wav_bytes(duration_seconds: float = 0.25, sample_rate: int = 16000) -> bytes:
    """Generate a tiny in-memory silent mono 16-bit WAV for fallback ASR connectivity probes."""
    buf = io.BytesIO()
    n_frames = max(1, int(sample_rate * duration_seconds))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<" + "h" * n_frames, *([0] * n_frames)))
    return buf.getvalue()


def _safe_error_message(error: Exception) -> str:
    if isinstance(error, ProviderStatus):
        return f"上游服务返回错误（{error.kind}）"
    if isinstance(error, AdapterError):
        labels = {
            "auth": "认证失败，请检查 API Key 是否正确。",
            "rate_limit": "请求触发限流，请稍后再试。",
            "timeout": "连接超时，请检查 API 地址与网络。",
            "unavailable": "无法连接目标服务，请检查 API 地址。",
            "invalid_response": "上游响应格式不符合预期。",
        }
        return labels.get(error.kind, f"连通测试失败（{error.kind}）。")
    if isinstance(error, ValueError):
        msg = str(error)
        if "private" in msg.lower() or "loopback" in msg.lower():
            return "不允许访问内网或回环地址（如需接入本地模型，请开启 ALLOW_PRIVATE_MODEL_URLS=true）。"
        if "resolve" in msg.lower():
            return "无法解析 API 地址域名，请检查地址是否正确。"
        if "base url" in msg.lower():
            return "API 地址格式无效，需以 http:// 或 https:// 开头且不含查询参数。"
        return msg[:200]
    return "连通测试失败，请检查配置后重试。"


def _effective_api_key(row: dict) -> str:
    enc = row.get("api_key_encrypted")
    if enc:
        return secrets.decrypt_secret(enc)
    if row.get("provider_type") == "built-in":
        return get_settings().dashscope_api_key.strip()
    return ""


def _effective_has_api_key(row: dict) -> bool:
    if row.get("api_key_encrypted"):
        return True
    if row.get("provider_type") == "built-in":
        return has_dashscope_key()
    return False


def _effective_api_key_hint(row: dict) -> str:
    hint = row.get("api_key_hint") or ""
    if hint:
        return hint
    if row.get("provider_type") == "built-in" and has_dashscope_key():
        key = get_settings().dashscope_api_key.strip()
        return secrets.mask_api_key(key) if key else "****"
    return ""


def _effective_base_url(row: dict) -> str:
    raw = (row.get("base_url") or "").strip()
    if raw:
        return raw
    if row.get("provider_type") == "built-in":
        return dashscope_base_url()
    return ""


def _serialize_provider(row: dict, user_role: str, *, user_pref_enabled: bool | None = None) -> dict:
    is_builtin = row["provider_type"] == "built-in"
    is_admin = user_role == "ADMIN"
    global_enabled = bool(row["enabled"])
    effective_enabled = (global_enabled and (True if user_pref_enabled is None else bool(user_pref_enabled))) if is_builtin and not is_admin else global_enabled

    if is_builtin and not is_admin:
        return {
            "id": str(row["id"]),
            "category": row["category"],
            "provider_type": row["provider_type"],
            "name": row["name"],
            "enabled": effective_enabled,
            "global_enabled": global_enabled,
            "can_edit": False,
            "can_delete": False,
            "selected_model_count": len(_clean_model_list(row.get("selected_models") or [], pattern=_pattern_for_category(row["category"]))),
        }

    pattern = _pattern_for_category(row["category"])
    return {
        "id": str(row["id"]),
        "category": row["category"],
        "provider_type": row["provider_type"],
        "name": row["name"],
        "protocol": row["protocol"],
        "base_url": row["base_url"] or "",
        "api_key_hint": _effective_api_key_hint(row),
        "has_api_key": _effective_has_api_key(row),
        "supports_vision": bool(row.get("supports_vision", True)),
        "discovered_models": _clean_model_list(row.get("discovered_models") or [], pattern=pattern),
        "selected_models": _clean_model_list(row.get("selected_models") or [], pattern=pattern),
        "enabled": effective_enabled,
        "global_enabled": global_enabled,
        "verified": bool(row["verified"]),
        "verified_at": row["verified_at"].isoformat() if row.get("verified_at") else None,
        "last_test_error": row.get("last_test_error"),
        "can_edit": True,
        "can_delete": not is_builtin,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


def ensure_builtin_providers(connection) -> None:
    """Idempotently seed the two built-in DashScope providers from current .env configuration."""
    env_ready = has_dashscope_key() and model_calls_enabled()
    base_url = dashscope_base_url()

    video_discovered = _clean_model_list([qwen_model_id(), qwen_flash_model_id(), deepseek_model_id()])
    video_selected = _clean_model_list(available_models()) or video_discovered[:1]

    asr_discovered = _clean_model_list([m[0] for m in PREDEFINED_ASR_MODELS], pattern=ASR_MODEL_ID_PATTERN)
    asr_selected = _clean_model_list(available_asr_models(), pattern=ASR_MODEL_ID_PATTERN) or asr_discovered[:1]

    connection.execute(
        """INSERT INTO model_providers (
               owner_user_id, builtin_key, category, provider_type, name, protocol,
               base_url, api_key_encrypted, api_key_hint, supports_vision,
               discovered_models, selected_models, enabled, verified, verified_at, sort_order
           ) VALUES (
               NULL, %s, 'video', 'built-in', %s, 'openai_compat',
               %s, NULL, '', true,
               %s, %s, %s, %s, CASE WHEN %s THEN now() ELSE NULL END, 10
           )
           ON CONFLICT (builtin_key) DO NOTHING""",
        (
            BUILTIN_VIDEO_KEY,
            "千问 DashScope",
            base_url,
            Jsonb(video_discovered),
            Jsonb(video_selected),
            env_ready,
            env_ready,
            env_ready,
        ),
    )
    connection.execute(
        """INSERT INTO model_providers (
               owner_user_id, builtin_key, category, provider_type, name, protocol,
               base_url, api_key_encrypted, api_key_hint, supports_vision,
               discovered_models, selected_models, enabled, verified, verified_at, sort_order
           ) VALUES (
               NULL, %s, 'asr', 'built-in', %s, 'dashscope_filetrans',
               %s, NULL, '', false,
               %s, %s, %s, %s, CASE WHEN %s THEN now() ELSE NULL END, 10
           )
           ON CONFLICT (builtin_key) DO NOTHING""",
        (
            BUILTIN_ASR_KEY,
            "千问 DashScope",
            base_url,
            Jsonb(asr_discovered),
            Jsonb(asr_selected),
            env_ready,
            env_ready,
            env_ready,
        ),
    )


def _fetch_provider_for_access(connection, provider_id: UUID, user_id: UUID, user_role: str, *, require_edit: bool = False) -> dict:
    row = connection.execute("SELECT * FROM model_providers WHERE id=%s", (provider_id,)).fetchone()
    if row is None:
        raise NotFoundError("PROVIDER_NOT_FOUND", "模型供应商不存在。")
    if row["provider_type"] == "built-in":
        if require_edit and user_role != "ADMIN":
            raise ForbiddenError("ADMIN_REQUIRED", "仅管理员可修改内置模型供应商配置。")
        return row
    if str(row["owner_user_id"]) != str(user_id):
        raise NotFoundError("PROVIDER_NOT_FOUND", "模型供应商不存在。")
    return row


def _user_pref_map(connection, user_id: UUID) -> dict[str, bool]:
    rows = connection.execute(
        "SELECT provider_id, enabled FROM user_builtin_provider_prefs WHERE user_id=%s",
        (user_id,),
    ).fetchall()
    return {str(r["provider_id"]): bool(r["enabled"]) for r in rows}


def _list_provider_rows_for_user(connection, user_id: UUID) -> list[dict]:
    ensure_builtin_providers(connection)
    return connection.execute(
        """SELECT * FROM model_providers
           WHERE provider_type = 'built-in' OR owner_user_id = %s
           ORDER BY category ASC, sort_order ASC, created_at ASC, id ASC""",
        (user_id,),
    ).fetchall()


def list_providers(user_id: UUID, user_role: str) -> list[dict]:
    with database.connect(bounded=True) as connection:
        rows = _list_provider_rows_for_user(connection, user_id)
        prefs = _user_pref_map(connection, user_id)
        return [
            _serialize_provider(row, user_role, user_pref_enabled=prefs.get(str(row["id"])))
            for row in rows
        ]


def create_provider(
    user_id: UUID,
    *,
    category: str,
    name: str,
    protocol: str | None = None,
    base_url: str = "",
    api_key: str | None = None,
    supports_vision: bool = True,
    discovered_models: list[str] | None = None,
    selected_models: list[str] | None = None,
) -> dict:
    if category not in VALID_CATEGORIES:
        raise InputError("INVALID_CATEGORY", "模型分类无效。", 422)
    cleaned_name = (name or "").strip()
    if not 1 <= len(cleaned_name) <= 64:
        raise InputError("INVALID_PROVIDER_NAME", "供应商名称长度需在 1 到 64 个字符之间。", 422)
    resolved_protocol = protocol or "openai_compat"
    if resolved_protocol not in VALID_PROTOCOLS:
        raise InputError("INVALID_PROTOCOL", "协议类型无效。", 422)
    if category == "video" and resolved_protocol != "openai_compat":
        raise InputError("INVALID_PROTOCOL", "视频处理模型仅支持 OpenAI 兼容协议。", 422)

    cleaned_url = (base_url or "").strip()
    if cleaned_url:
        try:
            parse_base_url(cleaned_url)
        except ValueError:
            raise InputError("INVALID_BASE_URL", "API 地址格式无效，需以 http:// 或 https:// 开头且不含查询参数。", 422) from None

    enc_key: str | None = None
    hint = ""
    cleaned_key = api_key.strip() if isinstance(api_key, str) else ""
    if cleaned_key:
        enc_key = secrets.encrypt_secret(cleaned_key)
        hint = secrets.mask_api_key(cleaned_key)

    pattern = _pattern_for_category(category)
    disc = _clean_model_list(discovered_models or [], pattern=pattern)
    sel = _clean_model_list(selected_models or [], pattern=pattern)
    for m in sel:
        if m not in disc:
            disc.append(m)

    with database.connect(bounded=True) as connection:
        row = connection.execute(
            """INSERT INTO model_providers (
                   owner_user_id, builtin_key, category, provider_type, name, protocol,
                   base_url, api_key_encrypted, api_key_hint, supports_vision,
                   discovered_models, selected_models, enabled, verified, sort_order
               ) VALUES (
                   %s, NULL, %s, 'custom', %s, %s,
                   %s, %s, %s, %s,
                   %s, %s, false, false, 100
               )
               RETURNING *""",
            (
                user_id,
                category,
                cleaned_name,
                resolved_protocol,
                cleaned_url,
                enc_key,
                hint,
                bool(supports_vision) if category == "video" else False,
                Jsonb(disc),
                Jsonb(sel),
            ),
        ).fetchone()
    return _serialize_provider(row, "USER")


def _apply_provider_updates(connection, row: dict, updates: dict) -> dict:
    category = row["category"]
    pattern = _pattern_for_category(category)

    name = row["name"]
    if "name" in updates and updates["name"] is not None:
        cleaned_name = str(updates["name"]).strip()
        if not 1 <= len(cleaned_name) <= 64:
            raise InputError("INVALID_PROVIDER_NAME", "供应商名称长度需在 1 到 64 个字符之间。", 422)
        name = cleaned_name

    protocol = row["protocol"]
    connection_changed = False
    if "protocol" in updates and updates["protocol"] is not None:
        cand = str(updates["protocol"]).strip()
        if cand not in VALID_PROTOCOLS or (category == "video" and cand != "openai_compat"):
            raise InputError("INVALID_PROTOCOL", "协议类型无效。", 422)
        if cand != protocol:
            protocol = cand
            connection_changed = True

    base_url = row["base_url"] or ""
    if "base_url" in updates and updates["base_url"] is not None:
        cleaned_url = str(updates["base_url"]).strip()
        if cleaned_url:
            try:
                parse_base_url(cleaned_url)
            except ValueError:
                raise InputError("INVALID_BASE_URL", "API 地址格式无效，需以 http:// 或 https:// 开头且不含查询参数。", 422) from None
        if cleaned_url != base_url:
            base_url = cleaned_url
            connection_changed = True

    api_key_encrypted = row.get("api_key_encrypted")
    api_key_hint = row.get("api_key_hint") or ""
    raw_key = updates.get("api_key")
    if isinstance(raw_key, str) and raw_key.strip():
        cleaned_key = raw_key.strip()
        api_key_encrypted = secrets.encrypt_secret(cleaned_key)
        api_key_hint = secrets.mask_api_key(cleaned_key)
        connection_changed = True

    supports_vision = bool(row.get("supports_vision", True))
    if category == "video" and "supports_vision" in updates and updates["supports_vision"] is not None:
        supports_vision = bool(updates["supports_vision"])

    disc = _clean_model_list(row.get("discovered_models") or [], pattern=pattern)
    if "discovered_models" in updates and updates["discovered_models"] is not None:
        disc = _clean_model_list(updates["discovered_models"], pattern=pattern)

    sel = _clean_model_list(row.get("selected_models") or [], pattern=pattern)
    if "selected_models" in updates and updates["selected_models"] is not None:
        sel = _clean_model_list(updates["selected_models"], pattern=pattern)
        for m in sel:
            if m not in disc:
                disc.append(m)

    verified = bool(row["verified"])
    verified_at = row.get("verified_at")
    enabled = bool(row["enabled"])
    last_test_error = row.get("last_test_error")

    if connection_changed:
        verified = False
        verified_at = None
        enabled = False
        last_test_error = None
    elif not sel and enabled:
        enabled = False

    updated = connection.execute(
        """UPDATE model_providers
           SET name=%s, protocol=%s, base_url=%s, api_key_encrypted=%s, api_key_hint=%s,
               supports_vision=%s, discovered_models=%s, selected_models=%s,
               enabled=%s, verified=%s, verified_at=%s, last_test_error=%s, updated_at=now()
           WHERE id=%s
           RETURNING *""",
        (
            name,
            protocol,
            base_url,
            api_key_encrypted,
            api_key_hint,
            supports_vision,
            Jsonb(disc),
            Jsonb(sel),
            enabled,
            verified,
            verified_at,
            last_test_error,
            row["id"],
        ),
    ).fetchone()
    return updated


def update_provider(user_id: UUID, user_role: str, provider_id: str, updates: dict) -> dict:
    pid = _parse_uuid(provider_id)
    assert pid is not None
    with database.connect(bounded=True) as connection:
        row = _fetch_provider_for_access(connection, pid, user_id, user_role, require_edit=True)
        updated = _apply_provider_updates(connection, row, updates)
        return _serialize_provider(updated, user_role)


def toggle_provider(user_id: UUID, user_role: str, provider_id: str, enabled: bool) -> dict:
    pid = _parse_uuid(provider_id)
    assert pid is not None
    with database.connect(bounded=True) as connection:
        row = _fetch_provider_for_access(connection, pid, user_id, user_role, require_edit=False)
        is_builtin = row["provider_type"] == "built-in"

        if is_builtin and user_role != "ADMIN":
            if enabled and not row["enabled"]:
                raise ConflictError("PROVIDER_DISABLED_BY_ADMIN", "该内置供应商已被管理员停用。")
            connection.execute(
                """INSERT INTO user_builtin_provider_prefs (user_id, provider_id, enabled, updated_at)
                   VALUES (%s, %s, %s, now())
                   ON CONFLICT (user_id, provider_id)
                   DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = now()""",
                (user_id, pid, bool(enabled)),
            )
            return _serialize_provider(row, user_role, user_pref_enabled=bool(enabled))

        if not enabled:
            updated = connection.execute(
                "UPDATE model_providers SET enabled=false, updated_at=now() WHERE id=%s RETURNING *",
                (pid,),
            ).fetchone()
            return _serialize_provider(updated, user_role)

        if not row["verified"]:
            raise ConflictError("PROVIDER_NOT_VERIFIED", "请先填写必要信息并通过连通性测试后再启用。")

        pattern = _pattern_for_category(row["category"])
        disc = _clean_model_list(row.get("discovered_models") or [], pattern=pattern)
        sel = _clean_model_list(row.get("selected_models") or [], pattern=pattern)
        if not sel and disc:
            sel = [disc[0]]
        if not sel:
            raise ConflictError("NO_MODELS_SELECTED", "请至少选择或添加一个模型后再启用。")

        updated = connection.execute(
            """UPDATE model_providers
               SET enabled=true, selected_models=%s, updated_at=now()
               WHERE id=%s
               RETURNING *""",
            (Jsonb(sel), pid),
        ).fetchone()
        return _serialize_provider(updated, user_role)


def _probe_dashscope_asr(scheme: str, host: str, port: int | None, api_key: str, probe_model: str) -> list[str]:
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    path = "/api/v1/uploads?" + urlencode({"action": "getPolicy", "model": probe_model})
    http_transport.json_request(
        host,
        "GET",
        path,
        headers,
        None,
        lambda: True,
        scheme=scheme,
        port=port,
        timeout=PROBE_TIMEOUT_SECONDS,
    )
    return [m[0] for m in PREDEFINED_ASR_MODELS]


def _probe_openai_models_endpoint(scheme: str, host: str, port: int | None, base_path: str, api_key: str) -> tuple[list[str], int | None]:
    """Try GET {base_path}/models. Returns (model_ids, http_status_if_rejected)."""
    path = f"{base_path}/models" if base_path else "/models"
    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    connection = open_connection(scheme, host, port, timeout=PROBE_TIMEOUT_SECONDS)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        status = response.status
        if status in (403, 404, 405):
            return [], status
        if not 200 <= status < 300:
            raise ProviderStatus(status)
        try:
            payload = read_bounded_json(response, lambda: True, max_bytes=MAX_RESPONSE_BYTES)
        except AdapterError:
            return [], status
    except TimeoutError:
        raise AdapterError("timeout") from None
    except OSError:
        raise AdapterError("unavailable") from None
    finally:
        connection.close()

    data = payload.get("data")
    models: list[str] = []
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(item["id"].strip())
            elif isinstance(item, str):
                models.append(item.strip())
    return models, None


def _probe_video_completion_fallback(
    scheme: str,
    host: str,
    port: int | None,
    base_path: str,
    api_key: str,
    model_id: str,
) -> None:
    path = f"{base_path}/chat/completions" if base_path else "/chat/completions"
    body = encode_json_payload({
        "model": model_id,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
        "stream": False,
    })
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    http_transport.json_request(
        host,
        "POST",
        path,
        headers,
        body,
        lambda: True,
        scheme=scheme,
        port=port,
        timeout=PROBE_TIMEOUT_SECONDS,
    )


def _probe_asr_transcription_fallback(
    scheme: str,
    host: str,
    port: int | None,
    base_path: str,
    api_key: str,
    model_id: str,
) -> None:
    path = f"{base_path}/audio/transcriptions" if base_path else "/audio/transcriptions"
    wav_bytes = _make_silent_wav_bytes()
    body, multipart_ct = encode_multipart_transcription(
        "probe.wav",
        wav_bytes,
        "audio/wav",
        model_id,
        response_format="json",
    )
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": multipart_ct,
        "Accept": "application/json",
    }
    connection = open_connection(scheme, host, port, timeout=PROBE_TIMEOUT_SECONDS)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        if not 200 <= response.status < 300:
            raise ProviderStatus(response.status)
        # Drain response cleanly (some providers return empty JSON for silence).
        response.read(MAX_RESPONSE_BYTES)
    except TimeoutError:
        raise AdapterError("timeout") from None
    except OSError:
        raise AdapterError("unavailable") from None
    finally:
        connection.close()


def test_provider(user_id: UUID, user_role: str, provider_id: str, updates: dict | None = None) -> dict:
    pid = _parse_uuid(provider_id)
    assert pid is not None
    with database.connect(bounded=True) as connection:
        row = _fetch_provider_for_access(connection, pid, user_id, user_role, require_edit=True)
        if updates:
            row = _apply_provider_updates(connection, row, updates)

    api_key = _effective_api_key(row)
    base_url = _effective_base_url(row)
    category = row["category"]
    protocol = row["protocol"]
    pattern = _pattern_for_category(category)
    existing_disc = _clean_model_list(row.get("discovered_models") or [], pattern=pattern)
    existing_sel = _clean_model_list(row.get("selected_models") or [], pattern=pattern)

    error_msg: str | None = None
    discovered: list[str] = list(existing_disc)

    if not api_key:
        error_msg = "请先填写 API Key。"
    elif not base_url:
        error_msg = "请先填写 API 地址。"
    else:
        allow_private = True if row["provider_type"] == "built-in" else None
        try:
            scheme, host, port, base_path = validate_outbound_url(base_url, allow_private=allow_private)
            if protocol == "dashscope_filetrans":
                probe_model = existing_sel[0] if existing_sel else (existing_disc[0] if existing_disc else PREDEFINED_ASR_MODELS[0][0])
                found = _probe_dashscope_asr(scheme, host, port, api_key, probe_model)
                for m in _clean_model_list(found, pattern=pattern):
                    if m not in discovered:
                        discovered.append(m)
                try:
                    api_models, _ = _probe_openai_models_endpoint(scheme, host, port, base_path, api_key)
                    clean_api = _clean_model_list(api_models, pattern=pattern)
                    for m in _filter_asr_models(clean_api, fallback_all=False):
                        if m not in discovered:
                            discovered.append(m)
                except Exception:
                    logger.debug("Optional /models discovery skipped for dashscope_filetrans provider %s", pid)
            else:
                found, fallback_status = _probe_openai_models_endpoint(scheme, host, port, base_path, api_key)
                clean_found = _clean_model_list(found, pattern=pattern)
                if category == "asr" and clean_found:
                    clean_found = _filter_asr_models(clean_found, fallback_all=True)
                if clean_found:
                    for m in clean_found:
                        if m not in discovered:
                            discovered.append(m)
                elif fallback_status is not None or not found:
                    manual_candidates = existing_sel or existing_disc
                    if manual_candidates:
                        if category == "video":
                            _probe_video_completion_fallback(scheme, host, port, base_path, api_key, manual_candidates[0])
                        else:
                            _probe_asr_transcription_fallback(scheme, host, port, base_path, api_key, manual_candidates[0])
                    elif fallback_status is not None:
                        raise ValueError("该接口不支持自动拉取模型列表，请先手动添加至少一个模型 ID 后再测试。")
                    else:
                        raise ValueError("未读取到可用模型，请手动添加模型 ID 后再测试。")
        except Exception as exc:
            error_msg = _safe_error_message(exc)

    with database.connect(bounded=True) as connection:
        if error_msg is None:
            next_sel = list(existing_sel)
            if not next_sel and discovered:
                next_sel = [discovered[0]]
            auto_enable = bool(next_sel)
            updated = connection.execute(
                """UPDATE model_providers
                   SET discovered_models=%s, selected_models=%s,
                       verified=true, verified_at=now(), enabled=%s,
                       last_test_error=NULL, updated_at=now()
                   WHERE id=%s
                   RETURNING *""",
                (Jsonb(discovered), Jsonb(next_sel), auto_enable, pid),
            ).fetchone()
            return {"ok": True, "error": None, "provider": _serialize_provider(updated, user_role)}

        updated = connection.execute(
            """UPDATE model_providers
               SET verified=false, verified_at=NULL, enabled=false,
                   last_test_error=%s, updated_at=now()
               WHERE id=%s
               RETURNING *""",
            (error_msg[:300], pid),
        ).fetchone()
        return {"ok": False, "error": error_msg, "provider": _serialize_provider(updated, user_role)}


def delete_provider(user_id: UUID, provider_id: str) -> None:
    pid = _parse_uuid(provider_id)
    assert pid is not None
    with database.connect(bounded=True) as connection:
        row = connection.execute("SELECT * FROM model_providers WHERE id=%s", (pid,)).fetchone()
        if row is None:
            raise NotFoundError("PROVIDER_NOT_FOUND", "模型供应商不存在。")
        if row["provider_type"] == "built-in":
            raise ForbiddenError("CANNOT_DELETE_BUILTIN", "内置模型供应商不可移除。")
        if str(row["owner_user_id"]) != str(user_id):
            raise NotFoundError("PROVIDER_NOT_FOUND", "模型供应商不存在。")
        connection.execute("DELETE FROM model_providers WHERE id=%s", (pid,))


def _available_from_connection(connection, user_id: UUID, user_role: str) -> dict:
    rows = _list_provider_rows_for_user(connection, user_id)
    prefs = _user_pref_map(connection, user_id)
    result = {
        "video": {"providers": [], "default": None},
        "asr": {"providers": [], "default": None},
    }
    for row in rows:
        is_builtin = row["provider_type"] == "built-in"
        if not row["enabled"]:
            continue
        if is_builtin and user_role != "ADMIN" and not prefs.get(str(row["id"]), True):
            continue
        category = row["category"]
        models = _clean_model_list(row.get("selected_models") or [], pattern=_pattern_for_category(category))
        if not models:
            continue
        group = {
            "provider_id": str(row["id"]),
            "provider_name": row["name"],
            "provider_type": row["provider_type"],
            "models": models,
        }
        result[category]["providers"].append(group)
        if result[category]["default"] is None:
            result[category]["default"] = {
                "provider_id": str(row["id"]),
                "model_id": models[0],
            }
    return result


def list_available_models_for_user(user_id: UUID, user_role: str) -> dict:
    with database.connect(bounded=True) as connection:
        return _available_from_connection(connection, user_id, user_role)


def validate_user_model_choice(
    connection,
    user_id: UUID,
    user_role: str,
    category: str,
    model_id: str | None,
    provider_id: str | UUID | None = None,
) -> tuple[str, UUID | None]:
    """Validate and resolve a user's selected (model_id, provider_id) pair against DB providers."""
    available = _available_from_connection(connection, user_id, user_role)
    groups = available[category]["providers"]
    if not groups:
        label = "视频处理模型" if category == "video" else "语音转写模型 (ASR)"
        raise InputError("NO_ENABLED_MODEL", f"当前没有已启用的{label}，请先在「设置 → 模型」中配置并启用。", 409)

    cleaned_model = model_id.strip() if isinstance(model_id, str) and model_id.strip() else None
    parsed_pid = _parse_uuid(provider_id, field_name="model_provider_id" if category == "video" else "asr_provider_id")

    if parsed_pid is not None:
        target_group = next((g for g in groups if g["provider_id"] == str(parsed_pid)), None)
        if target_group is None:
            raise InputError("MODEL_DISABLED", "所选模型供应商暂未启用或无权访问。", 409)
        if cleaned_model is None:
            return target_group["models"][0], parsed_pid
        if cleaned_model not in target_group["models"]:
            raise InputError("MODEL_DISABLED", "所选模型在该供应商中未启用。", 409)
        return cleaned_model, parsed_pid

    if cleaned_model is None:
        default_entry = available[category]["default"]
        return default_entry["model_id"], UUID(default_entry["provider_id"])

    for g in groups:
        if cleaned_model in g["models"]:
            return cleaned_model, UUID(g["provider_id"])

    raise InputError("INVALID_MODEL", "所选模型不存在或暂未启用。请刷新后重新选择。", 422)


def is_task_model_enabled(connection, task: dict) -> bool:
    """Return True if the task's video model (and provider if recorded) is currently enabled for the task owner."""
    ensure_builtin_providers(connection)
    user_id = task["user_id"]
    user_row = connection.execute("SELECT role FROM users WHERE id=%s", (user_id,)).fetchone()
    user_role = user_row["role"] if user_row else "USER"
    pid = task.get("requested_model_provider_id")
    model_id = task.get("requested_model")

    if pid is not None:
        row = connection.execute("SELECT * FROM model_providers WHERE id=%s", (pid,)).fetchone()
        if row is None or not row["enabled"]:
            return False
        if row["provider_type"] == "custom" and str(row["owner_user_id"]) != str(user_id):
            return False
        if row["provider_type"] == "built-in" and user_role != "ADMIN":
            pref = connection.execute(
                "SELECT enabled FROM user_builtin_provider_prefs WHERE user_id=%s AND provider_id=%s",
                (user_id, pid),
            ).fetchone()
            if pref is not None and not pref["enabled"]:
                return False
        models = _clean_model_list(row.get("selected_models") or [])
        return model_id in models

    available = _available_from_connection(connection, user_id, user_role)
    for g in available["video"]["providers"]:
        if model_id in g["models"]:
            return True
    return False


def _load_provider_for_task(category: str, provider_id, model_id: str | None, user_id) -> dict | None:
    with database.connect(bounded=True) as connection:
        ensure_builtin_providers(connection)
        if provider_id is not None:
            row = connection.execute("SELECT * FROM model_providers WHERE id=%s", (provider_id,)).fetchone()
            if row is not None and row["category"] == category:
                if row["provider_type"] == "built-in" or str(row["owner_user_id"]) == str(user_id):
                    return row
            return None
        # Legacy task fallback: find matching enabled provider (prefer built-in, then user's custom).
        rows = connection.execute(
            """SELECT * FROM model_providers
               WHERE category=%s AND enabled=true
                 AND (provider_type='built-in' OR owner_user_id=%s)
               ORDER BY sort_order ASC, created_at ASC""",
            (category, user_id),
        ).fetchall()
        for row in rows:
            models = _clean_model_list(row.get("selected_models") or [], pattern=_pattern_for_category(category))
            if model_id and model_id in models:
                return row
        return None


def has_any_enabled_provider_with_key() -> bool:
    """Used by worker in auto mode to avoid erroneously locking into offline demo mode."""
    try:
        with database.connect(bounded=True) as connection:
            ensure_builtin_providers(connection)
            rows = connection.execute(
                "SELECT provider_type, api_key_encrypted FROM model_providers WHERE category='video' AND enabled=true"
            ).fetchall()
            for row in rows:
                if row["api_key_encrypted"]:
                    return True
                if row["provider_type"] == "built-in" and has_dashscope_key():
                    return True
            return False
    except Exception:
        return False


def build_task_video_adapter(task: dict):
    """Build OpenAICompatibleModelAdapter dynamically from DB provider config for a task."""
    model_id = (task.get("requested_model") or "").strip() or qwen_model_id()
    row = _load_provider_for_task("video", task.get("requested_model_provider_id"), model_id, task.get("user_id"))
    if row is None or not row["enabled"]:
        return None
    api_key = _effective_api_key(row)
    base_url = _effective_base_url(row)
    if not api_key or not base_url:
        return None
    is_builtin = row["provider_type"] == "built-in"
    if not is_builtin:
        validate_outbound_url(base_url, allow_private=None)
    return OpenAICompatibleModelAdapter(
        api_key,
        model_version=model_id,
        base_url=base_url,
        thinking_param="enable_thinking" if is_builtin else None,
        supports_vision=bool(row.get("supports_vision", True)),
        supports_visual_facts=bool(row.get("supports_vision", True)),
    )


def build_task_asr_adapter(task: dict):
    """Build an ASR adapter dynamically from DB provider config for a task."""
    model_id = (task.get("requested_asr_model") or "").strip() or None
    row = _load_provider_for_task("asr", task.get("requested_asr_provider_id"), model_id, task.get("user_id"))
    if row is None:
        settings = get_settings()
        if not settings.dashscope_api_key:
            raise AdapterError("unavailable")
        return DashScopeFileTransAsrAdapter(settings.dashscope_api_key, model_version=model_id or PREDEFINED_ASR_MODELS[0][0])

    if not row["enabled"]:
        raise AdapterError("unavailable")
    api_key = _effective_api_key(row)
    base_url = _effective_base_url(row)
    if not api_key or not base_url:
        raise AdapterError("unavailable")

    models = _clean_model_list(row.get("selected_models") or [], pattern=ASR_MODEL_ID_PATTERN)
    resolved_model = model_id or (models[0] if models else PREDEFINED_ASR_MODELS[0][0])
    is_builtin = row["provider_type"] == "built-in"
    if not is_builtin:
        validate_outbound_url(base_url, allow_private=None)

    if row["protocol"] == "dashscope_filetrans":
        return DashScopeFileTransAsrAdapter(api_key, model_version=resolved_model, base_url=base_url)
    return OpenAICompatibleAsrAdapter(
        api_key,
        model_version=resolved_model,
        base_url=base_url,
        allow_private=True if is_builtin else None,
    )
