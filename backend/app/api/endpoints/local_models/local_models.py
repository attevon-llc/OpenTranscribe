"""Local model library: list, install and cancel (#1246) - super_admin only.

- ``GET  /admin/local-models``                     - the catalog with what the engine has installed
  and serves, and the install in progress
- ``POST /admin/local-models/install``             - install one model through the engine (one at a
  time)
- ``POST /admin/local-models/licence-acceptances`` - accept the current licence of a model (D15):
  a catalog model or an NVIDIA streaming model of the live engine
- ``POST /admin/local-models/install/cancel``      - stop an install
- ``POST /admin/local-models/uninstall``           - remove an installed optional model that is
  not the active one
- ``POST /admin/local-models/precision``           - serve an installed native Whisper model at
  another precision the engine lists (``local_model_precision.py``)

Only catalog ids are accepted: the engine's model set is derived from the catalog, never from
input. The engine downloads, checks and verifies the set itself (``services/local_models/
engine_install.py``); progress is read here, so a reload loses nothing. Activating an installed
model is ``/asr-settings/local-model/set``; the engine serves an installed Whisper or Parakeet
set at once, a live streaming set from its next start.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from sqlalchemy.orm import Session

from app import models
from app.api.endpoints.auth.dependencies import get_current_active_superuser
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core import local_asr_catalog as catalog
from app.db.base import get_db
from app.schemas.local_models import LicenceAcceptanceRequest
from app.schemas.local_models import LicenceAcceptanceResponse
from app.schemas.local_models import LocalModelCancelRequest
from app.schemas.local_models import LocalModelCancelResponse
from app.schemas.local_models import LocalModelCatalogResponse
from app.schemas.local_models import LocalModelEntry
from app.schemas.local_models import LocalModelInstallRequest
from app.schemas.local_models import LocalModelInstallState
from app.schemas.local_models import LocalModelUninstallRequest
from app.schemas.local_models import LocalModelUninstallResponse
from app.services.local_models import catalog_profile
from app.services.local_models import engine_install
from app.services.local_models import licence_acceptance
from app.services.local_models import licence_acknowledgement
from app.services.local_models import live_streaming_catalog
from app.services.local_models import model_precision
from app.services.local_models import streaming_models
from app.services.local_models.engine_install import ERROR_MESSAGES
from app.utils.lite_mode import refuse_on_lite

logger = logging.getLogger(__name__)
router = APIRouter()


def _error(status_code: int, code: str, **extra: Any) -> HTTPException:
    """An error body with a stable code and a fixed sentence (never exception text)."""
    detail = {"code": code, "message": ERROR_MESSAGES[code], **extra}
    return HTTPException(status_code=status_code, detail=detail)


def _audit(request: Request, actor: models.User, action: str, model_id: str, **extra: str) -> None:
    client_ip, user_agent = _get_client_info(request)
    audit_logger.log(
        event_type=AuditEventType.ADMIN_SETTINGS_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=actor.id,
        username=str(actor.email),
        source_ip=client_ip,
        user_agent=user_agent,
        details={"setting": "local_whisper_model", "action": action, "model": model_id, **extra},
    )


def _active_model() -> str:
    from app.services.local_models.model_choice import deployment_model_name

    return deployment_model_name()


def _installable(model_id: str) -> engine_install.Installable | None:
    """The catalog or streaming model ``model_id`` names, or ``None``."""
    return catalog.get(catalog.canonical_id(model_id.strip()) or "") or live_streaming_catalog.get(
        model_id.strip()
    )


def _installing(
    sets: dict[str, Any], models_: tuple[engine_install.Installable, ...]
) -> str | None:
    """The model whose install is in progress, if any."""
    for m in models_:
        job = engine_install.job_of(m.id, sets.get(engine_install.set_name(m)))
        if job is not None and job.status in engine_install.ACTIVE_STATUSES:
            return m.id
    return None


@router.get("", response_model=LocalModelCatalogResponse)
def list_local_models(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> LocalModelCatalogResponse:
    """The catalog with what the engine has installed and serves, and the install in progress."""
    refuse_on_lite("local_asr_unavailable")
    active = catalog.canonical_id(_active_model())
    profile = catalog_profile.catalog_profile(db)
    offered = catalog.offered_models(profile)
    accepted = licence_acceptance.accepted_map(
        db, (*offered, *live_streaming_catalog.STREAMING_MODELS)
    )
    read = engine_install.read_sets()
    sets = read or {}
    served = {m.id for m in offered if (st := sets.get(engine_install.set_name(m))) and st.served}
    entries = []
    for m in offered:
        status = sets.get(engine_install.set_name(m))
        entries.append(
            LocalModelEntry(
                id=m.id,
                display_name=m.display_name,
                repo_id=m.repo_id,
                approx_bytes=m.approx_bytes,
                vram_hint_gb=m.vram_hint_gb,
                language_support=m.language_support,
                supports_translation=m.supports_translation,
                is_default=m.is_default,
                family=m.family,
                language_count=m.language_count,
                timestamp_grid_ms=m.timestamp_grid_ms,
                licence_id=m.licence_id,
                licence_url=m.licence_url,
                commercial_use=m.commercial_use,
                restricted=m.tier == "restricted",
                recommended_for=list(m.recommended_for),
                licence_acceptance_required=m.acceptance_required,
                licence_accepted=accepted.get(m.id, True),
                licence_version=m.licence_sha256 or None,
                installed=engine_install.is_installed(status),
                served=m.id in served,
                install=engine_install.job_of(m.id, status),
                is_active=m.id == active,
                precisions=model_precision.precision_options(m, status),
                precision=model_precision.chosen_precision(status),
                precision_pending=status is not None and status.precision_pending,
            )
        )
    return LocalModelCatalogResponse(
        models=entries,
        streaming_models=streaming_models.entries(accepted, sets),
        profile=profile,
        engine_reachable=read is not None,
        installing=_installing(sets, (*offered, *live_streaming_catalog.STREAMING_MODELS)),
        active_model=_active_model(),
    )


@router.post("/install", status_code=202, response_model=LocalModelInstallState)
@limiter.limit("5/minute", key_func=user_or_ip_key)
def start_local_model_install(
    request: Request,
    body: LocalModelInstallRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> LocalModelInstallState:
    """Ask the engine to install one model. One install runs at a time, deployment-wide."""
    refuse_on_lite("local_asr_unavailable")
    entry = _installable(body.model_id)
    if entry is None:
        raise _error(400, "unknown_local_model")
    if isinstance(entry, catalog.LocalAsrModel):
        catalog_profile.require_offered(entry, db)
        licence_acknowledgement.require_acknowledged(entry, body.acknowledged_licence_id)
    if not licence_acceptance.is_accepted(db, entry):
        raise _error(409, "licence_not_accepted")
    from app.utils.hf_hub_offline import hf_offline_requested

    if hf_offline_requested():
        raise _error(409, "downloads_disabled_offline")
    sets = engine_install.read_sets()
    if sets is None:
        raise _error(503, "engine_unavailable")
    if engine_install.is_installed(sets.get(engine_install.set_name(entry))):
        raise _error(409, "local_model_already_installed")
    try:
        state = engine_install.start(entry)
    except engine_install.InstallRefusedError as refused:
        raise _error(refused.status_code, refused.code) from None
    acknowledged = (
        {"licence_acknowledged": entry.licence_id}
        if isinstance(entry, catalog.LocalAsrModel)
        and licence_acknowledgement.requires_acknowledgement(entry)
        else {}
    )
    _audit(request, current_user, "install_started", entry.id, **acknowledged)
    return state


@router.post("/licence-acceptances", status_code=201, response_model=LicenceAcceptanceResponse)
@limiter.limit("10/minute", key_func=user_or_ip_key)
def accept_model_licence(
    request: Request,
    body: LicenceAcceptanceRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> LicenceAcceptanceResponse:
    """Record that this administrator accepted the model's current licence version.

    The line goes into the engine's own record file first (the engine reads that file, so this is
    what makes the model loadable), then into the database. The body must carry the version the
    administrator was shown: a licence that changed in between is refused, never accepted blind.
    """
    refuse_on_lite("local_asr_unavailable")
    model_id = body.model_id.strip()
    entry: licence_acceptance.LicensedModel | None = catalog.get(
        catalog.canonical_id(model_id) or ""
    ) or live_streaming_catalog.get(model_id)
    if entry is None or not entry.acceptance_required:
        raise _error(400, "unknown_local_model")
    if body.licence_version != entry.licence_sha256:
        raise _error(409, "licence_version_changed")
    try:
        licence_acceptance.append_admin_acceptance(entry, user_uuid=current_user.uuid)
    except OSError:
        logger.error("Could not write the licence record", exc_info=True)
        raise _error(503, "licence_not_recorded") from None
    licence_acceptance.import_file(db)
    db.commit()
    _audit(request, current_user, "licence_accepted", entry.id)
    return LicenceAcceptanceResponse(model_id=entry.id, licence_version=entry.licence_sha256)


@router.post("/install/cancel", response_model=LocalModelCancelResponse)
@limiter.limit("10/minute", key_func=user_or_ip_key)
def cancel_local_model_install(
    request: Request,
    body: LocalModelCancelRequest,
    response: Response,
    current_user: models.User = Depends(get_current_active_superuser),
) -> LocalModelCancelResponse:
    """Stop the install of one model at its next file chunk or step.

    Files already verified on disk stay, so the next install resumes.
    """
    refuse_on_lite("local_asr_unavailable")
    entry = _installable(body.model_id)
    if entry is None:
        raise _error(400, "unknown_local_model")
    try:
        found = engine_install.cancel(entry)
    except engine_install.InstallRefusedError as refused:
        raise _error(refused.status_code, refused.code) from None
    if not found:
        raise _error(404, "no_model_install")
    _audit(request, current_user, "install_cancelled", entry.id)
    return LocalModelCancelResponse(model_id=entry.id, cancelled=True)


@router.post("/uninstall", response_model=LocalModelUninstallResponse)
@limiter.limit("10/minute", key_func=user_or_ip_key)
def uninstall_local_model(
    request: Request,
    body: LocalModelUninstallRequest,
    response: Response,
    current_user: models.User = Depends(get_current_active_superuser),
) -> LocalModelUninstallResponse:
    """Remove an installed model's files through the engine.

    Refused for the active model and the default one; the engine refuses a model it is loading or
    running, one every installation provisions, and any removal while an install runs.
    """
    refuse_on_lite("local_asr_unavailable")
    entry = _installable(body.model_id)
    if entry is None:
        raise _error(400, "unknown_local_model")
    if isinstance(entry, catalog.LocalAsrModel):
        if entry.is_default:
            raise _error(409, "local_model_required")
        if entry.id == catalog.canonical_id(_active_model()):
            raise _error(409, "local_model_active")
    try:
        removed = engine_install.uninstall(entry)
    except engine_install.InstallRefusedError as refused:
        raise _error(refused.status_code, refused.code) from None
    _audit(request, current_user, "uninstalled", entry.id)
    return LocalModelUninstallResponse(model_id=entry.id, removed=removed)
