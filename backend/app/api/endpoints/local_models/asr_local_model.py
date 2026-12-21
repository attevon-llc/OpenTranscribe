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
from app.services.local_models import catalog_profile
from app.services.local_models import engine_install
from app.services.local_models import licence_acceptance
from app.services.local_models import model_replacement
from app.services.system.system_setting_queries import find_system_setting
from app.utils.client_ip import known_client_ip
from app.utils.lite_mode import refuse_on_lite

router = APIRouter()
logger = logging.getLogger(__name__)


@router.get("/local-model/active")
def get_active_local_model(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Return the active local model, the served models it may be, and any replacement.

    The stored (or environment) name is read as the model the engine runs
    (``local_asr_catalog.served_model_id``): a model the engine does not serve reads as the
    default, and ``model_replacement`` names what was asked for so the panel can say so.
    """
    from app.services.asr.model_discovery import served_local_models

    setting = find_system_setting(db, "asr.local_model")
    configured = str(setting.value) if setting and setting.value else settings.WHISPER_MODEL
    active_model = local_asr_catalog.served_model_id(configured)
    offered = {m.id for m in catalog_profile.offered_models(db)}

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

    return {
        "active_model": active_model,
        "source": "database" if (setting and setting.value) else "environment",
        "available_models": [m for m in served_local_models() if m["short_name"] in offered],
        "model_info": model_info,
        "model_replacement": model_replacement.replacement_notice(db, configured),
    }


@router.post("/local-model/replacement-notice/dismiss", status_code=204)
@limiter.limit(get_api_rate_limit(), key_func=user_or_ip_key)
def dismiss_local_model_replacement_notice(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> None:
    """Mark the upgrade's model replacement notice as seen (admin only)."""
    model_replacement.dismiss_notice(db)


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

    Stores the model name in SystemSettings, the one source of truth: every job names it, and
    each engine swaps the Whisper model it holds for it (one at a time, the previous one given
    back once idle), so the change applies from the next file and nothing is restarted. Lite has no local
    Whisper: 409 ``local_asr_unavailable`` (#1228).
    """
    refuse_on_lite("local_asr_unavailable")
    requested = body.model_name.strip()
    if not requested:
        raise HTTPException(status_code=400, detail="model_name is required")

    # Only catalog models can be selected (#1246). Aliases such as `crisperwhisper`, the authors'
    # repository name `nyrahealth/CrisperWhisper` and an engine id (`whisper-large-v1`) resolve
    # to their catalog entry; any other name, including an arbitrary `org/repo`, is refused.
    entry = local_asr_catalog.find(requested)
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
    # A model the engine does not serve now would fail the next job: install it from the model
    # library first (the engine serves a set as soon as it verifies; "Download and use" does both).
    if not engine_install.is_served(entry):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "local_model_not_installed",
                "message": "Install this model before choosing it.",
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

    # Picking a model answers the upgrade's replacement notice.
    model_replacement.dismiss_notice(db)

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
