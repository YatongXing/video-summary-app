"""Runtime model and ASR adapter factory backed strictly by database model_providers."""

from __future__ import annotations

from app.ai.asr.dashscope import DashScopeFileTransAsrAdapter
from app.ai.asr.openai_compat import OpenAICompatibleAsrAdapter
from app.ai.contracts import AdapterError
from app.ai.http_transport import validate_outbound_url
from app.ai.models.openai_compat import OpenAICompatibleModelAdapter
from app.core import database, secrets
from app.services.provider_probe import clean_model_list


def _load_provider_for_task(category: str, provider_id, model_id: str | None, user_id) -> dict | None:
    with database.connect(bounded=True) as connection:
        if provider_id is not None:
            row = connection.execute("SELECT * FROM model_providers WHERE id=%s", (provider_id,)).fetchone()
            if row is not None and row["category"] == category:
                if row["scope"] == "global" or str(row["owner_user_id"]) == str(user_id):
                    return row
            return None
        rows = connection.execute(
            """SELECT * FROM model_providers
               WHERE category=%s AND enabled=true
                 AND (scope='global' OR owner_user_id=%s)
               ORDER BY sort_order ASC, created_at ASC""",
            (category, user_id),
        ).fetchall()
        for row in rows:
            models = clean_model_list(row.get("selected_models") or [])
            if model_id and model_id in models:
                return row
        return None


def _decrypt_key(row: dict) -> str:
    enc = row.get("api_key_encrypted")
    return secrets.decrypt_secret(enc) if enc else ""


def build_task_video_adapter(task: dict):
    """Build OpenAICompatibleModelAdapter dynamically from DB provider config for a task."""
    model_id = (task.get("requested_model") or "").strip()
    if not model_id:
        return None
    row = _load_provider_for_task("video", task.get("requested_model_provider_id"), model_id, task.get("user_id"))
    if row is None or not row["enabled"]:
        return None
    api_key = _decrypt_key(row)
    base_url = (row.get("base_url") or "").strip()
    if not api_key or not base_url:
        return None
    validate_outbound_url(base_url, allow_private=None)
    return OpenAICompatibleModelAdapter(
        api_key,
        model_version=model_id,
        base_url=base_url,
        supports_vision=bool(row.get("supports_vision", True)),
        supports_visual_facts=bool(row.get("supports_vision", True)),
    )


def build_task_asr_adapter(task: dict):
    """Build an ASR adapter dynamically from DB provider config for a task."""
    model_id = (task.get("requested_asr_model") or "").strip() or None
    row = _load_provider_for_task("asr", task.get("requested_asr_provider_id"), model_id, task.get("user_id"))
    if row is None or not row["enabled"]:
        raise AdapterError("unavailable", diagnostic_reason="asr_provider_required")
    api_key = _decrypt_key(row)
    base_url = (row.get("base_url") or "").strip()
    if not api_key or not base_url:
        raise AdapterError("unavailable", diagnostic_reason="asr_provider_misconfigured")

    models = clean_model_list(row.get("selected_models") or [])
    resolved_model = model_id or (models[0] if models else "")
    if not resolved_model:
        raise AdapterError("unavailable", diagnostic_reason="asr_model_missing")

    validate_outbound_url(base_url, allow_private=None)
    if row["protocol"] == "dashscope_filetrans":
        return DashScopeFileTransAsrAdapter(api_key, model_version=resolved_model, base_url=base_url)
    return OpenAICompatibleAsrAdapter(
        api_key,
        model_version=resolved_model,
        base_url=base_url,
    )
