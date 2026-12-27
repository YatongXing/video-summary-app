"""Dynamic model provider CRUD, global/personal scoping, and selection validation."""

from __future__ import annotations

from uuid import UUID

from psycopg.types.json import Jsonb

from app.ai.http_transport import parse_base_url
from app.core import database, secrets
from app.core.errors import ConflictError, ForbiddenError, InputError, NotFoundError
from app.services.provider_probe import clean_model_list, probe_provider

VALID_CATEGORIES = ("video", "asr")
VALID_SCOPES = ("global", "personal")
VALID_PROTOCOLS = ("openai_compat", "dashscope_filetrans")


def _parse_uuid(value: str | UUID | None, *, field_name: str = "provider_id") -> UUID | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value).strip())
    except (ValueError, TypeError):
        raise InputError("INVALID_PROVIDER_ID", f"{field_name} 无效。", 422) from None


def _serialize_provider(row: dict, user_role: str, *, user_pref_enabled: bool | None = None) -> dict:
    is_global = row["scope"] == "global"
    is_admin = user_role == "ADMIN"
    global_enabled = bool(row["enabled"])
    effective_enabled = (
        (global_enabled and (True if user_pref_enabled is None else bool(user_pref_enabled)))
        if is_global and not is_admin
        else global_enabled
    )

    if is_global and not is_admin:
        return {
            "id": str(row["id"]),
            "scope": row["scope"],
            "category": row["category"],
            "name": row["name"],
            "enabled": effective_enabled,
            "global_enabled": global_enabled,
            "can_edit": False,
            "can_delete": False,
            "selected_model_count": len(clean_model_list(row.get("selected_models") or [])),
        }

    return {
        "id": str(row["id"]),
        "scope": row["scope"],
        "category": row["category"],
        "name": row["name"],
        "protocol": row["protocol"],
        "base_url": row["base_url"] or "",
        "api_key_hint": row.get("api_key_hint") or "",
        "has_api_key": bool(row.get("api_key_encrypted")),
        "supports_vision": bool(row.get("supports_vision", True)),
        "discovered_models": clean_model_list(row.get("discovered_models") or []),
        "selected_models": clean_model_list(row.get("selected_models") or []),
        "enabled": effective_enabled,
        "global_enabled": global_enabled,
        "verified": bool(row["verified"]),
        "verified_at": row["verified_at"].isoformat() if row.get("verified_at") else None,
        "last_test_error": row.get("last_test_error"),
        "can_edit": True,
        "can_delete": True,
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
        "updated_at": row["updated_at"].isoformat() if row.get("updated_at") else None,
    }


def _fetch_provider_for_access(
    connection,
    provider_id: UUID,
    user_id: UUID,
    user_role: str,
    *,
    require_edit: bool = False,
) -> dict:
    row = connection.execute("SELECT * FROM model_providers WHERE id=%s", (provider_id,)).fetchone()
    if row is None:
        raise NotFoundError("PROVIDER_NOT_FOUND", "模型供应商不存在。")
    if row["scope"] == "global":
        if require_edit and user_role != "ADMIN":
            raise ForbiddenError("ADMIN_REQUIRED", "仅管理员可修改全局共享模型供应商配置。")
        return row
    if str(row["owner_user_id"]) != str(user_id):
        raise NotFoundError("PROVIDER_NOT_FOUND", "模型供应商不存在。")
    return row


def _user_pref_map(connection, user_id: UUID) -> dict[str, bool]:
    rows = connection.execute(
        "SELECT provider_id, enabled FROM user_global_provider_prefs WHERE user_id=%s",
        (user_id,),
    ).fetchall()
    return {str(r["provider_id"]): bool(r["enabled"]) for r in rows}


def _list_provider_rows_for_user(connection, user_id: UUID) -> list[dict]:
    return connection.execute(
        """SELECT * FROM model_providers
           WHERE scope = 'global' OR owner_user_id = %s
           ORDER BY category ASC, CASE WHEN scope = 'global' THEN 0 ELSE 1 END, sort_order ASC, created_at ASC, id ASC""",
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
    user_role: str,
    *,
    scope: str = "personal",
    category: str,
    name: str,
    protocol: str | None = None,
    base_url: str = "",
    api_key: str | None = None,
    supports_vision: bool = True,
    discovered_models: list[str] | None = None,
    selected_models: list[str] | None = None,
) -> dict:
    if scope not in VALID_SCOPES:
        raise InputError("INVALID_SCOPE", "供应商作用域无效。", 422)
    if scope == "global" and user_role != "ADMIN":
        raise ForbiddenError("ADMIN_REQUIRED", "仅管理员可创建全局共享模型供应商。")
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

    disc = clean_model_list(discovered_models or [])
    sel = clean_model_list(selected_models or [])
    for m in sel:
        if m not in disc:
            disc.append(m)

    owner_id = None if scope == "global" else user_id
    sort_order = 10 if scope == "global" else 100

    with database.connect(bounded=True) as connection:
        row = connection.execute(
            """INSERT INTO model_providers (
                   scope, owner_user_id, category, name, protocol,
                   base_url, api_key_encrypted, api_key_hint, supports_vision,
                   discovered_models, selected_models, enabled, verified, sort_order
               ) VALUES (
                   %s, %s, %s, %s, %s,
                   %s, %s, %s, %s,
                   %s, %s, false, false, %s
               )
               RETURNING *""",
            (
                scope,
                owner_id,
                category,
                cleaned_name,
                resolved_protocol,
                cleaned_url,
                enc_key,
                hint,
                bool(supports_vision) if category == "video" else False,
                Jsonb(disc),
                Jsonb(sel),
                sort_order,
            ),
        ).fetchone()
    return _serialize_provider(row, user_role)


def _apply_provider_updates(connection, row: dict, updates: dict) -> dict:
    category = row["category"]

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

    disc = clean_model_list(row.get("discovered_models") or [])
    if "discovered_models" in updates and updates["discovered_models"] is not None:
        disc = clean_model_list(updates["discovered_models"])

    sel = clean_model_list(row.get("selected_models") or [])
    if "selected_models" in updates and updates["selected_models"] is not None:
        sel = clean_model_list(updates["selected_models"])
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

    return connection.execute(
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
        is_global = row["scope"] == "global"

        if is_global and user_role != "ADMIN":
            if enabled and not row["enabled"]:
                raise ConflictError("PROVIDER_DISABLED_BY_ADMIN", "该全局供应商已被管理员停用。")
            connection.execute(
                """INSERT INTO user_global_provider_prefs (user_id, provider_id, enabled, updated_at)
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

        disc = clean_model_list(row.get("discovered_models") or [])
        sel = clean_model_list(row.get("selected_models") or [])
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


def test_provider(user_id: UUID, user_role: str, provider_id: str, updates: dict | None = None) -> dict:
    pid = _parse_uuid(provider_id)
    assert pid is not None
    with database.connect(bounded=True) as connection:
        row = _fetch_provider_for_access(connection, pid, user_id, user_role, require_edit=True)
        if updates:
            row = _apply_provider_updates(connection, row, updates)

    enc = row.get("api_key_encrypted")
    api_key = secrets.decrypt_secret(enc) if enc else ""
    base_url = (row.get("base_url") or "").strip()
    existing_disc = clean_model_list(row.get("discovered_models") or [])
    existing_sel = clean_model_list(row.get("selected_models") or [])

    discovered, error_msg = probe_provider(
        category=row["category"],
        protocol=row["protocol"],
        base_url=base_url,
        api_key=api_key,
        existing_discovered=existing_disc,
        existing_selected=existing_sel,
    )

    with database.connect(bounded=True) as connection:
        if error_msg is None:
            next_sel = list(existing_sel)
            if not next_sel and discovered:
                next_sel = [discovered[0]]
            updated = connection.execute(
                """UPDATE model_providers
                   SET discovered_models=%s, selected_models=%s,
                       verified=true, verified_at=now(), enabled=%s,
                       last_test_error=NULL, updated_at=now()
                   WHERE id=%s
                   RETURNING *""",
                (Jsonb(discovered), Jsonb(next_sel), bool(next_sel), pid),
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


def delete_provider(user_id: UUID, user_role: str, provider_id: str) -> None:
    pid = _parse_uuid(provider_id)
    assert pid is not None
    with database.connect(bounded=True) as connection:
        _fetch_provider_for_access(connection, pid, user_id, user_role, require_edit=True)
        connection.execute("DELETE FROM model_providers WHERE id=%s", (pid,))


def available_models_from_connection(connection, user_id: UUID, user_role: str) -> dict:
    rows = _list_provider_rows_for_user(connection, user_id)
    prefs = _user_pref_map(connection, user_id)
    result = {
        "video": {"providers": [], "default": None},
        "asr": {"providers": [], "default": None},
    }
    for row in rows:
        if not row["enabled"]:
            continue
        if row["scope"] == "global" and user_role != "ADMIN" and not prefs.get(str(row["id"]), True):
            continue
        category = row["category"]
        models = clean_model_list(row.get("selected_models") or [])
        if not models:
            continue
        group = {
            "provider_id": str(row["id"]),
            "provider_name": row["name"],
            "scope": row["scope"],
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
        return available_models_from_connection(connection, user_id, user_role)


def validate_user_model_choice(
    connection,
    user_id: UUID,
    user_role: str,
    category: str,
    model_id: str | None,
    provider_id: str | UUID | None = None,
    *,
    optional: bool = False,
    allow_global_default: bool = True,
) -> tuple[str | None, UUID | None]:
    """Validate and resolve a user's selected (model_id, provider_id) pair against DB providers."""
    available = available_models_from_connection(connection, user_id, user_role)
    groups = available[category]["providers"]
    cleaned_model = model_id.strip() if isinstance(model_id, str) and model_id.strip() else None
    parsed_pid = _parse_uuid(provider_id, field_name="model_provider_id" if category == "video" else "asr_provider_id")

    if not groups:
        if optional and cleaned_model is None and parsed_pid is None:
            return None, None
        label = "视频处理模型" if category == "video" else "语音转写模型 (ASR)"
        raise InputError("NO_ENABLED_MODEL", f"当前没有已启用的{label}，请先在「模型管理」中配置并启用。", 409)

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
        if not allow_global_default:
            personal_groups = [g for g in groups if g.get("scope") == "personal" and g.get("models")]
            if not personal_groups:
                if optional:
                    return None, None
                label = "视频处理模型" if category == "video" else "语音转写模型 (ASR)"
                raise InputError("NO_ENABLED_MODEL", f"当前没有已启用的个人{label}，请先在「模型管理」中配置并启用。", 409)
            return personal_groups[0]["models"][0], UUID(personal_groups[0]["provider_id"])
        default_entry = available[category]["default"]
        return default_entry["model_id"], UUID(default_entry["provider_id"])

    for g in groups:
        if cleaned_model in g["models"]:
            return cleaned_model, UUID(g["provider_id"])

    raise InputError("INVALID_MODEL", "所选模型不存在或暂未启用。请刷新后重新选择。", 422)


def is_task_model_enabled(connection, task: dict) -> bool:
    """Return True if the task's video model is currently enabled for the task owner."""
    user_id = task["user_id"]
    user_row = connection.execute("SELECT role FROM users WHERE id=%s", (user_id,)).fetchone()
    user_role = user_row["role"] if user_row else "USER"
    pid = task.get("requested_model_provider_id")
    model_id = task.get("requested_model")

    available = available_models_from_connection(connection, user_id, user_role)
    if pid is not None:
        return any(
            g["provider_id"] == str(pid) and model_id in g["models"]
            for g in available["video"]["providers"]
        )
    return any(model_id in g["models"] for g in available["video"]["providers"])
