"""Local Whisper model control: which local model is active.

These routes were part of ``asr_settings`` and so were hidden whenever the deployment turned
off ``asr.user_providers`` (bring-your-own cloud ASR keys), which also took away the
super_admin's ability to pin the local model. They are gated on ``asr.model_selection``
instead (see ``app/api/router.py``) and keep their ``/asr-settings/local-model/*`` paths.
"""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import models
from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.auth import get_current_active_user
from app.api.rate_limit import get_api_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core import local_asr_catalog
from app.core.config import settings
from app.db.base import get_db
from app.services.asr.catalog import ASR_PROVIDER_CATALOG
from app.services.local_models import cache as local_model_cache
from app.services.local_models import catalog_profile
from app.services.local_models import licence_acceptance
from app.services.system_setting_queries import find_system_setting
from app.utils.client_ip import known_client_ip
from app.utils.lite_mode import refuse_on_lite

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/local-model/active")
def get_active_local_model(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Return the active local Whisper model name and available downloaded models."""
    from app.services.asr.model_discovery import discover_local_models

    setting = find_system_setting(db, "asr.local_model")
    active_model = setting.value if setting and setting.value else settings.WHISPER_MODEL

    # Look up catalog info for the active model
    local_models = ASR_PROVIDER_CATALOG.get("local", {}).get("models", [])
    model_info: dict[str, Any] = {}
    for m in local_models:
        if m["id"] == active_model:
            model_info = {
                "display_name": m.get("display_name", active_model),
                "description": m.get("description", ""),
                "supports_translation": m.get("supports_translation", True),
                "supports_diarization": m.get("supports_diarization", True),
                "language_support": m.get("language_support", "multilingual"),
                # The numbers behind ``description``, so the UI can say it in the reader's
                # language instead of showing the catalog's English sentence.
                "vram_hint_gb": m.get("vram_hint_gb"),
                "is_default": bool(m.get("is_default", False)),
            }
            break
    # English-only ".en" variants (tiny.en, base.en, …) are not in the catalog but are
    # English-only. Resolve them before the substring loop so they are not mis-matched to
    # the multilingual base entry (e.g. "tiny.en" -> "tiny").
    if not model_info and active_model.endswith(".en"):
        model_info = {
            "display_name": active_model,
            "description": "English-only Whisper model",
            "supports_translation": False,
            "supports_diarization": True,
            "language_support": "english_only",
        }
    # Substring match for models like "large-v3-turbo" in custom repo names
    if not model_info:
        sorted_models = sorted(local_models, key=lambda x: len(x["id"]), reverse=True)
        for m in sorted_models:
            if m["id"] in active_model:
                model_info = {
                    "display_name": m.get("display_name", active_model),
                    "description": m.get("description", ""),
                    "supports_translation": m.get("supports_translation", True),
                    "supports_diarization": m.get("supports_diarization", True),
                    "language_support": m.get("language_support", "multilingual"),
                    "vram_hint_gb": m.get("vram_hint_gb"),
                    "is_default": bool(m.get("is_default", False)),
                }
                break

    return {
        "active_model": active_model,
        "source": "database" if (setting and setting.value) else "environment",
        "available_models": discover_local_models(),
        "model_info": model_info,
    }


class _SetLocalModelRequest(BaseModel):
    model_name: str


@router.post("/local-model/set")
@limiter.limit(get_api_rate_limit(), key_func=user_or_ip_key)
def set_active_local_model(
    request: Request,
    body: _SetLocalModelRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> Any:
    """Set the active local Whisper model (admin only).

    Stores the model name in SystemSettings. The engine loads the model for each job, so
    the change applies from the next file and nothing is restarted. Lite has no local
    Whisper: 409 ``local_asr_unavailable`` (#1228).
    """
    refuse_on_lite("local_asr_unavailable")
    requested = body.model_name.strip()
    if not requested:
        raise HTTPException(status_code=400, detail="model_name is required")

    # Only catalog models can be selected (#1246). Aliases such as `crisperwhisper` and the
    # PyTorch checkpoint `nyrahealth/CrisperWhisper` (no CT2 model.bin, so faster-whisper cannot
    # load it) resolve to their loadable catalog entry; any other name, including an arbitrary
    # `org/repo`, is refused.
    model_id = local_asr_catalog.canonical_id(requested)
    entry = local_asr_catalog.get(model_id) if model_id else None
    if entry is None:
        raise HTTPException(
            status_code=400,
            detail={
                "code": "unknown_local_model",
                "message": "This model is not in the list of supported local models.",
            },
        )
    catalog_profile.require_offered(entry, db)
    licence_acceptance.require_accepted(db, entry)
    # Only a Whisper model can be the active local model; Parakeet is chosen by ASR family.
    if entry.family != "whisper":
        raise HTTPException(
            status_code=400,
            detail={
                "code": "local_model_not_pinnable",
                "message": "Only Whisper models can be the active local model.",
            },
        )
    # The engine loads the model from the cache with no network; a model that is not fully on
    # disk would fail the next job.
    if not local_model_cache.is_complete(entry.repo_id, entry.required_files):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "local_model_not_downloaded",
                "message": "Download this model before activating it.",
            },
        )
    model_name = entry.id

    from app.models.system_settings import SystemSettings

    setting = find_system_setting(db, "asr.local_model")
    if setting:
        setting.value = model_name
    else:
        setting = SystemSettings(
            key="asr.local_model",
            value=model_name,
            description="Active local Whisper model set by admin",
        )
        db.add(setting)
    db.commit()

    logger.info("Admin %s set local ASR model to '%s'", current_user.email, model_name)
    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=current_user.id,
        username=str(current_user.email),
        source_ip=known_client_ip(request),
        details={"setting": "local_whisper_model", "action": "set", "model": model_name},
    )

    return {
        "model_name": model_name,
        "message": f"Local model set to '{model_name}'. It applies from the next file.",
    }
