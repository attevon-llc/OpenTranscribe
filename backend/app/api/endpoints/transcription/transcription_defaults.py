"""Admin deployment defaults for speech detection (``/admin/transcription-defaults``)."""

from __future__ import annotations

import logging
from dataclasses import asdict

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from sqlalchemy.orm import Session

from app import models
from app.api.endpoints.auth import get_current_admin_user
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.db.base import get_db
from app.schemas.transcription_settings import AsrFamily
from app.services.transcription import transcription_defaults as defaults
from app.utils.client_ip import known_client_ip

logger = logging.getLogger(__name__)

router = APIRouter()


class VadDefaults(BaseModel):
    """The deployment's transcription defaults: speech detection and the ASR engine preference."""

    vad_threshold: float
    vad_min_silence_ms: int
    vad_min_speech_ms: int
    vad_speech_pad_ms: int
    asr_family: str
    verbatim_fillers: bool


class VadDefaultsUpdate(BaseModel):
    """Fields to change; omitted fields keep their stored value."""

    model_config = ConfigDict(extra="forbid")

    vad_threshold: float | None = Field(default=None, ge=0.1, le=0.95)
    vad_min_silence_ms: int | None = Field(default=None, ge=100, le=5000)
    vad_min_speech_ms: int | None = Field(default=None, ge=50, le=5000)
    vad_speech_pad_ms: int | None = Field(default=None, ge=0, le=2000)
    asr_family: AsrFamily | None = None
    verbatim_fillers: bool | None = None


def _current(db: Session) -> VadDefaults:
    return VadDefaults.model_validate(
        {
            **asdict(defaults.get_deployment_vad_defaults(db)),
            "asr_family": defaults.get_deployment_asr_family(db),
            "verbatim_fillers": defaults.get_deployment_verbatim_fillers(db),
        }
    )


@router.get("/transcription-defaults", response_model=VadDefaults)
def get_transcription_defaults(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_admin_user),
) -> VadDefaults:
    """Return the deployment's speech-detection defaults."""
    return _current(db)


@router.put("/transcription-defaults", response_model=VadDefaults)
def put_transcription_defaults(
    request: Request,
    body: VadDefaultsUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_admin_user),
) -> VadDefaults:
    """Update the deployment defaults (only provided fields)."""
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields provided to update")
    family = updates.pop("asr_family", None)
    verbatim = updates.pop("verbatim_fillers", None)
    if updates:
        defaults.set_deployment_vad_defaults(db, updates)
    if family is not None:
        defaults.set_deployment_asr_family(db, family)
    if verbatim is not None:
        defaults.set_deployment_verbatim_fillers(db, verbatim)
    updates = body.model_dump(exclude_none=True)
    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=current_user.id,
        username=str(current_user.email),
        source_ip=known_client_ip(request),
        details={
            "area": "transcription.defaults",
            "changed": {k: updates[k] for k in sorted(updates)},
        },
    )
    logger.info("Admin %s updated VAD deployment defaults: %s", current_user.email, sorted(updates))
    return _current(db)
