"""
API endpoints for user ASR (Automatic Speech Recognition) settings management.

Follows the same pattern as llm_settings.py for consistency. Pinning the local Whisper model
lives in ``asr_local_model`` (a different capability gate). The provider catalog/status and
the connection tests live in ``asr_provider_catalog`` and ``asr_connection_tests``; they are
spliced in around the configuration CRUD below so the route table keeps its order.
"""

import logging
from datetime import UTC
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from sqlalchemy.orm import Session

from app import models
from app import schemas
from app.api.deps_context import get_current_context
from app.api.endpoints.asr import asr_connection_tests
from app.api.endpoints.asr import asr_provider_catalog
from app.api.endpoints.asr.asr_config_state import _clear_active_asr_setting
from app.api.endpoints.asr.asr_config_state import _clear_asr_shared_active_references
from app.api.endpoints.asr.asr_config_state import _config_to_dict
from app.api.endpoints.asr.asr_config_state import _get_active_asr_config_id
from app.api.endpoints.asr.asr_config_state import _get_config_or_404
from app.api.endpoints.asr.asr_config_state import _reset_diarizer_references
from app.api.endpoints.asr.asr_config_state import _set_active_asr_configuration
from app.api.endpoints.asr.asr_config_state import _validate_region
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.transcription.pipeline_settings import plan_issues_out
from app.db.base import get_db
from app.schemas.pipeline import ASRSwitchResult
from app.services.access.request_context import RequestContext
from app.services.accounts.user_setting_queries import list_user_ids_holding_value
from app.services.accounts.user_setting_queries import users_by_id
from app.services.asr import asr_provider_policy
from app.services.asr.asr_config_queries import asr_config_uuid_by_id
from app.services.asr.asr_config_queries import delete_all_own_asr_configs
from app.services.asr.asr_config_queries import find_own_asr_config_by_name
from app.services.asr.asr_config_queries import list_own_asr_configs
from app.services.asr.asr_config_queries import list_promotable_asr_configs
from app.services.asr.asr_config_queries import list_shared_asr_configs
from app.services.asr.asr_config_queries import user_has_asr_config
from app.services.asr.asr_switch_plan import SwitchOutcome
from app.services.asr.asr_switch_plan import assess_asr_switch
from app.services.local_models.model_choice import require_offered_local_model
from app.services.transcription.pipeline_plan_inputs import plan_for_user
from app.utils.encryption import encrypt_api_key
from app.utils.encryption import test_encryption
from app.utils.lite_mode import refuse_on_lite

logger = logging.getLogger(__name__)

# Registration order is the pre-split route table's order exactly. Routes are spliced rather
# than ``include_router``-ed because FastAPI refuses to nest a router whose path is empty
# (``POST ""``) under an empty prefix.
router = APIRouter()
router.routes.extend(asr_provider_catalog.router.routes)


def _refuse_if_introduced(outcome: SwitchOutcome) -> None:
    """409 ``{code, message}`` for a speaker-detection error the switch would introduce.

    Same shape and rule as ``PUT /user-settings/transcription``: the stable code and its
    fixed sentence, never exception text (``services/asr_switch_plan``).
    """
    if outcome.refusal is not None:
        raise HTTPException(
            status_code=409,
            detail={"code": outcome.refusal.code, "message": outcome.refusal.message},
        )


def _refuse_if_switching_off_strands_holders(
    db: Session, config: Any, request: Request | None, *, exclude_user_id: int | None = None
) -> None:
    """409 when taking ``config`` away would send a user who runs on it to a broken default.

    An inactive configuration is treated as absent (#1207), so switching one off IS a switch
    for every user whose active pointer names it: its owner, and anyone it is shared with.
    Unsharing or deleting a shared configuration moves its members the same way, which is why
    those paths call this too, with ``exclude_user_id`` set to the owner (whose own pointer is
    handled by the caller). Each holder is assessed like ``clear-active`` (#1225, #1228); the
    first refusal wins.
    """
    holders = list_user_ids_holding_value(
        db, "active_asr_config_id", str(config.id), exclude_user_id=exclude_user_id
    )
    for holder_id in holders:
        _refuse_if_introduced(assess_asr_switch(db, holder_id, None, request=request))


@router.get("", response_model=schemas.ASRSettingsList)
def list_asr_settings(
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """List the current user's ASR configurations and those shared within their tenant."""
    current_user = ctx.user

    configs = list_own_asr_configs(db, current_user.id)
    active_config_id = _get_active_asr_config_id(db, current_user.id)

    # Resolve active UUID from the already-fetched list — no 3rd DB query needed.
    active_uuid = None
    if active_config_id:
        active = next((c for c in configs if c.id == active_config_id), None)
        if active and active.is_active:
            active_uuid = str(active.uuid)

    # Fetch shared configs from other users in the caller's active tenant
    shared_configs = list_shared_asr_configs(db, current_user.id, ctx.org_id)
    owner_ids = {c.user_id for c in shared_configs}
    owners = users_by_id(db, owner_ids)

    return {
        "configs": [_config_to_dict(c) for c in configs],
        "shared_configs": [
            _config_to_dict(c, owner=owners.get(c.user_id), is_own=False) for c in shared_configs
        ],
        "active_config_id": active_config_id,
        "active_config_uuid": active_uuid,
    }


@router.get("/config/{config_uuid}", response_model=schemas.UserASRSettingsResponse)
def get_asr_config(
    config_uuid: UUID,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """Get a specific ASR configuration by UUID (API key is never returned)."""
    current_user = ctx.user
    config = _get_config_or_404(db, config_uuid, current_user.id, shared_in=ctx)
    return _config_to_dict(config)


@router.post("", status_code=201)
def create_asr_config(
    request: Request,
    settings_in: schemas.UserASRSettingsCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Create a new ASR configuration.

    The user's first config is auto-activated unless it was created inactive or that would make
    their stored speaker detection choice unrunnable (issue #1225); ``auto_activated`` says which, and
    ``pipeline_issues`` describes the pipeline in effect afterwards. On lite a ``local``
    config is refused (409 ``local_asr_unavailable``, #1228): it could never transcribe.
    """
    from app.models.user_asr_settings import UserASRSettings

    model_name = settings_in.model_name
    if settings_in.provider.value == "local":
        refuse_on_lite("local_asr_unavailable")
        model_name = require_offered_local_model(model_name, db)
    asr_provider_policy.refuse_config_change(
        db, current_user, settings_in.provider.value, carries_credential=True
    )

    # Duplicate name check
    existing = find_own_asr_config_by_name(db, current_user.id, settings_in.name)
    if existing:
        raise HTTPException(
            status_code=409,
            detail=f"Configuration named '{settings_in.name}' already exists",
        )

    encrypted_key = None
    if settings_in.api_key:
        if not test_encryption():
            raise HTTPException(status_code=500, detail="Encryption system is not working properly")
        encrypted_key = encrypt_api_key(settings_in.api_key)
        if not encrypted_key:
            raise HTTPException(status_code=500, detail="Failed to encrypt API key")

    encrypted_access_key_id = None
    if settings_in.access_key_id:
        if not test_encryption():
            raise HTTPException(status_code=500, detail="Encryption system is not working properly")
        encrypted_access_key_id = encrypt_api_key(settings_in.access_key_id)
        if not encrypted_access_key_id:
            raise HTTPException(status_code=500, detail="Failed to encrypt access key ID")

    # Check before insert whether the user already has any config (determines auto-activate).
    # This avoids a second count query after the INSERT.
    has_existing = user_has_asr_config(db, current_user.id)

    is_shared = bool(settings_in.is_shared)
    config = UserASRSettings(
        user_id=current_user.id,
        name=settings_in.name,
        provider=settings_in.provider.value,
        model_name=model_name,
        api_key=encrypted_key,
        access_key_id=encrypted_access_key_id,
        base_url=settings_in.base_url,
        region=settings_in.region,
        is_active=settings_in.is_active,
        is_shared=is_shared,
        shared_at=datetime.now(UTC) if is_shared else None,
    )
    db.add(config)
    db.commit()
    db.refresh(config)

    # Auto-activate the user's first config, unless it would break their speaker detection
    # choice: a silent switch into an error combination is what #1225 rules out.
    auto_activated = False
    if not has_existing and config.is_active:
        outcome = assess_asr_switch(db, current_user.id, config, request=request)
        if outcome.refusal is None:
            _set_active_asr_configuration(db, current_user.id, config.id)
            auto_activated = True
        else:
            logger.info(
                "Not auto-activating ASR config %s for user %d: %s",
                config.uuid,
                current_user.id,
                outcome.refusal.code,
            )

    result = _config_to_dict(config)
    result["auto_activated"] = auto_activated
    result["pipeline_issues"] = plan_issues_out(plan_for_user(db, current_user.id, request=request))
    return result


def _refuse_if_update_strands_holders(
    db: Session,
    config: Any,
    settings_in: schemas.UserASRSettingsUpdate,
    request: Request,
    current_user: models.User,
) -> None:
    """409 when switching the config off, or unsharing it, would strand a user on a default."""
    turning_off = "is_active" in settings_in.model_fields_set and settings_in.is_active is False
    if turning_off and config.is_active:
        _refuse_if_switching_off_strands_holders(db, config, request)
    elif (
        config.is_shared
        and "is_shared" in settings_in.model_fields_set
        and not settings_in.is_shared
    ):
        # Unsharing moves every member to the default, exactly as switching it off does.
        _refuse_if_switching_off_strands_holders(
            db, config, request, exclude_user_id=current_user.id
        )


def _refuse_if_provider_policy_forbids(
    db: Session,
    current_user: models.User,
    config: Any,
    settings_in: schemas.UserASRSettingsUpdate,
) -> None:
    supplies_key = any(
        isinstance(getattr(settings_in, field), str) and getattr(settings_in, field).strip()
        for field in ("api_key", "access_key_id")
    )
    if supplies_key or "provider" in settings_in.model_fields_set:
        asr_provider_policy.refuse_config_change(
            db,
            current_user,
            settings_in.provider.value if settings_in.provider else str(config.provider),
            carries_credential=bool(supplies_key),
        )


def _apply_name_update(
    db: Session, config: Any, settings_in: schemas.UserASRSettingsUpdate, user_id: int
) -> None:
    """Rename the config, refusing a name another of the user's configs already holds."""

    new_name = settings_in.name
    if new_name != config.name:
        dup = find_own_asr_config_by_name(db, user_id, new_name, exclude_id=config.id)
        if dup:
            raise HTTPException(
                status_code=409,
                detail=f"Configuration named '{new_name}' already exists",
            )
    config.name = new_name


def _apply_provider_update(config: Any, settings_in: schemas.UserASRSettingsUpdate) -> None:
    if settings_in.provider is None:
        # An explicit null would have crashed on ``.value`` as a 500; the column is not nullable.
        raise HTTPException(status_code=422, detail="provider cannot be null")
    new_provider = settings_in.provider.value
    if new_provider != config.provider:
        # Provider change invalidates the existing API key (it belongs to the old
        # provider's account).  Clear the stored key so the user is prompted to
        # supply a new one rather than inadvertently inheriting a stale credential.
        config.api_key = None
    config.provider = new_provider
    # Reset test status when provider changes
    config.test_status = None
    config.test_message = None
    config.last_tested = None


def _encrypt_replacement_secret(new_value: str | None, failure_detail: str) -> str | None:
    """Encrypt a deliberately supplied secret; None means "keep the stored one".

    The frontend sends "" when the user edits other fields without touching the secret
    field, so an empty or whitespace-only string (or null) never replaces the stored value.
    """
    if new_value is None or not new_value.strip():
        return None
    if not test_encryption():
        raise HTTPException(status_code=500, detail="Encryption system is not working properly")
    encrypted = encrypt_api_key(new_value)
    if not encrypted:
        raise HTTPException(status_code=500, detail=failure_detail)
    return encrypted


def _apply_sharing_update(
    db: Session, config: Any, settings_in: schemas.UserASRSettingsUpdate, user_id: int
) -> None:
    """Toggle is_shared, stamping or clearing shared_at and detaching other users on unshare."""
    new_shared = settings_in.is_shared
    if new_shared and not config.is_shared:
        config.is_shared = True
        config.shared_at = datetime.now(UTC)
    elif not new_shared and config.is_shared:
        config.is_shared = False
        config.shared_at = None
        _clear_asr_shared_active_references(db, config.id, exclude_user_id=user_id)


@router.put("/config/{config_uuid}", response_model=schemas.UserASRSettingsResponse)
def update_asr_config(
    request: Request,
    config_uuid: UUID,
    settings_in: schemas.UserASRSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> Any:
    """Update an existing ASR configuration (on lite, never into a ``local`` one, #1228).

    Turning a configuration OFF is refused with 409 ``{code, message}`` when a user whose
    active pointer names it (the owner, or a member of a shared one) would fall back to a
    default the stored speaker detection or the deployment cannot run (#1225, #1228).
    """
    if settings_in.provider is not None and settings_in.provider.value == "local":
        refuse_on_lite("local_asr_unavailable")

    config = _get_config_or_404(db, config_uuid, current_user.id)
    fields = settings_in.model_fields_set
    _refuse_if_update_strands_holders(db, config, settings_in, request, current_user)
    _refuse_if_provider_policy_forbids(db, current_user, config, settings_in)
    provider_after = settings_in.provider.value if settings_in.provider else config.provider
    if provider_after == "local" and fields & {"provider", "model_name"}:
        settings_in.model_name = require_offered_local_model(
            settings_in.model_name or config.model_name, db
        )

    # Cross-field region validation needs the effective provider (may be from existing config)
    if "region" in fields:
        incoming_provider = settings_in.provider.value if settings_in.provider else config.provider
        _validate_region(incoming_provider, settings_in.region)

    if "name" in fields:
        _apply_name_update(db, config, settings_in, current_user.id)
    if "provider" in fields:
        _apply_provider_update(config, settings_in)
    if "model_name" in fields:
        config.model_name = settings_in.model_name

    new_key = _encrypt_replacement_secret(
        settings_in.api_key if "api_key" in fields else None, "Failed to encrypt API key"
    )
    if new_key is not None:
        config.api_key = new_key
        # Reset test status only when key actually changes
        config.test_status = None

    new_akid = _encrypt_replacement_secret(
        settings_in.access_key_id if "access_key_id" in fields else None,
        "Failed to encrypt access key ID",
    )
    if new_akid is not None:
        config.access_key_id = new_akid
        config.test_status = None

    if "base_url" in fields:
        config.base_url = settings_in.base_url
    if "region" in fields:
        config.region = settings_in.region
    if "is_active" in fields:
        config.is_active = settings_in.is_active
    if "is_shared" in fields:
        _apply_sharing_update(db, config, settings_in, current_user.id)

    db.add(config)
    db.commit()
    db.refresh(config)

    return _config_to_dict(config)


@router.post("/set-active", response_model=ASRSwitchResult)
def set_active_asr_config(
    request: Request,
    body: schemas.SetActiveASRConfigRequest,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ASRSwitchResult:
    """Set the active ASR configuration for the current user.

    409 ``{code, message}`` when the switch would make the stored speaker detection choice
    unrunnable (issue #1225); 409 ``asr_config_inactive`` for a configuration whose
    ``is_active`` is off; otherwise ``pipeline_issues`` describes the new pipeline.
    """
    current_user = ctx.user
    config_uuid = body.resolved_uuid()
    if not config_uuid:
        raise HTTPException(status_code=400, detail="config_uuid (or uuid) is required")

    config = _get_config_or_404(db, config_uuid, current_user.id, shared_in=ctx)
    if not config.is_active:
        # An inactive configuration is never used, so activating it would only mislead.
        raise HTTPException(
            status_code=409,
            detail={
                "code": "asr_config_inactive",
                "message": "This configuration is switched off. Turn it on before activating it.",
            },
        )
    outcome = assess_asr_switch(db, current_user.id, config, request=request)
    _refuse_if_introduced(outcome)
    _set_active_asr_configuration(db, current_user.id, config.id)

    return ASRSwitchResult(
        message="Active ASR configuration updated",
        config_uuid=str(config.uuid),
        pipeline_issues=plan_issues_out(outcome.plan),
    )


@router.delete("/config/{config_uuid}", response_model=schemas.ASRConfigDeleted)
def delete_asr_config(
    request: Request,
    config_uuid: UUID,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> schemas.ASRConfigDeleted:
    """Delete an ASR configuration and report the pipeline it leaves (issue #1236).

    A speaker-detection choice naming this configuration (source ``asr_config``) is reset
    to the default for every user who held it (#1226); ``diarizer_source_reverted`` says
    whether the caller's was.

    If it was active, ``choose_after_active_delete`` picks what becomes active: the first
    remaining config that keeps the stored speaker detection choice runnable (#1225), else
    the cleared pointer. On lite, where clearing means local Whisper, a remaining config
    that can transcribe is kept instead, and with none the delete is refused (409
    ``local_asr_unavailable``, #1228). Otherwise deletion is never refused: a stored choice
    the remaining state cannot run comes back in ``pipeline_issues`` (as for
    ``set-active``), with ``config_uuid`` naming the config now active (``null``: none).
    """
    from app.services.asr.asr_switch_plan import active_delete_refusal
    from app.services.asr.asr_switch_plan import choose_after_active_delete

    config = _get_config_or_404(db, config_uuid, current_user.id)
    active_config_id = _get_active_asr_config_id(db, current_user.id)
    was_active = active_config_id == config.id
    config_id = config.id
    # An inactive config is never promoted: it would be active in name only.
    candidates = list_promotable_asr_configs(db, current_user.id, config_id) if was_active else []
    if was_active:
        refusal = active_delete_refusal(db, current_user.id, candidates, request=request)
        if refusal is not None:
            raise HTTPException(
                status_code=409, detail={"code": refusal.code, "message": refusal.message}
            )

    # Clean up other users who had this shared config active (preserve owner's for auto-promote)
    if config.is_shared:
        _refuse_if_switching_off_strands_holders(
            db, config, request, exclude_user_id=current_user.id
        )
        _clear_asr_shared_active_references(db, config.id, exclude_user_id=current_user.id)
    reverted = _reset_diarizer_references(db, [str(config.uuid)], current_user.id)

    db.delete(config)
    db.commit()

    promoted = None
    if was_active:
        promoted = choose_after_active_delete(db, current_user.id, candidates, request=request)
        if promoted is not None:
            _set_active_asr_configuration(db, current_user.id, promoted.id)
        else:
            _clear_active_asr_setting(db, current_user.id)
    active_uuid = None
    if promoted is not None:
        active_uuid = str(promoted.uuid)
    elif not was_active and active_config_id is not None:
        still_active = asr_config_uuid_by_id(db, active_config_id)
        active_uuid = str(still_active) if still_active is not None else None
    return schemas.ASRConfigDeleted(
        message="ASR configuration deleted",
        config_uuid=active_uuid,
        diarizer_source_reverted=reverted,
        pipeline_issues=plan_issues_out(plan_for_user(db, current_user.id, request=request)),
    )


@router.post("/clear-active", response_model=ASRSwitchResult)
def clear_active_asr_config(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> ASRSwitchResult:
    """Clear the active ASR configuration, reverting to the deployment default.

    409 ``{code, message}`` when that would make the stored speaker detection choice
    unrunnable (issue #1225); otherwise ``pipeline_issues`` describes the new pipeline.
    """
    outcome = assess_asr_switch(db, current_user.id, None, request=request)
    _refuse_if_introduced(outcome)
    _clear_active_asr_setting(db, current_user.id)
    return ASRSwitchResult(
        message="Reverted to local ASR default",
        pipeline_issues=plan_issues_out(outcome.plan),
    )


@router.delete("/all", response_model=schemas.ASRConfigDeleted)
def delete_all_asr_configs(
    request: Request,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_user),
) -> schemas.ASRConfigDeleted:
    """Delete all ASR configurations for the current user (reverts to system default).

    Speaker-detection choices naming any of them are reset like a single delete. On lite,
    where the default is local Whisper, deleting a user's configs is refused (409
    ``local_asr_unavailable``, #1228). Each shared configuration is treated as a single
    delete treats it: a member who runs on it is assessed first (the whole call is refused,
    and nothing is deleted, if any member would be stranded), and the members' active
    pointers are cleared with it.
    """

    rows = list_own_asr_configs(db, current_user.id)
    uuids = [str(row.uuid) for row in rows]
    if uuids:
        # Clearing every config clears the active one, and without a config lite would fall
        # back to local Whisper, which it does not ship (#1228). With nothing configured
        # there is nothing to delete and no fallback to introduce.
        refuse_on_lite("local_asr_unavailable")
    shared_ids = [int(row.id) for row in rows if row.is_shared]
    for row in rows:
        if row.is_shared:
            _refuse_if_switching_off_strands_holders(
                db, row, request, exclude_user_id=current_user.id
            )
    for config_id in shared_ids:
        _clear_asr_shared_active_references(db, config_id, exclude_user_id=current_user.id)
    reverted = _reset_diarizer_references(db, uuids, current_user.id)
    delete_all_own_asr_configs(db, current_user.id)
    _clear_active_asr_setting(db, current_user.id)
    db.commit()
    return schemas.ASRConfigDeleted(
        message="All ASR configurations deleted",
        config_uuid=None,
        diarizer_source_reverted=reverted,
        pipeline_issues=plan_issues_out(plan_for_user(db, current_user.id, request=request)),
    )


router.routes.extend(asr_connection_tests.router.routes)
