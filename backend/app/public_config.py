"""Public feedback contact and processing model choices."""
import os
import re
from fastapi import APIRouter,Response
from app.asr_adapter import available_asr_models, default_asr_model_id
from app.model_selection import available_models, default_model_id
from app.bilibili_import import enabled
router=APIRouter()


@router.get('/config/public')
def public_config(response:Response):
    value=os.getenv('SUPPORT_EMAIL','').strip()
    # Restrict to plain email syntax safe for a mailto URL, never headers/query.
    valid=(len(value)<=254 and bool(re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}",value)))
    response.headers['Cache-Control']='no-store'
    return {
        'support_email': value if valid else None,
        'default_model': default_model_id(),
        'available_models': available_models(),
        'default_asr_model': default_asr_model_id(),
        'available_asr_models': available_asr_models(),
        'bilibili_import_enabled': enabled(),
    }
