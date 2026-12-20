"""Admin API endpoints for DB-backed engine settings and Redis-backed metrics."""

from __future__ import annotations

import logging
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from sqlalchemy.orm import Session

from app import models

# Deployment configuration is the super_admin tier: this router
# switches engine families on and off.
from app.api.endpoints.auth import get_current_active_superuser
from app.core.constants.engine_roles import DEFAULT_ENGINE_FAMILIES
from app.core.constants.engine_roles import ENGINE_FAMILIES_KEY
from app.core.constants.engine_roles import ENGINE_FAMILY_NAMES
from app.core.constants.engine_roles import FORCED_ALIGNMENT_LANGUAGES_KEY
from app.core.constants.engine_roles import FORCED_ALIGNMENT_SUPPORTED_LANGUAGES
from app.core.env import env_raw
from app.core.env import is_truthy
from app.db.base import get_db
from app.engine_client.config import DEFAULT_BOUNDARY_ACOUSTIC_COSINE_MARGIN
from app.engine_client.config import DEFAULT_BOUNDARY_ACOUSTIC_MAX_WORD_DUR
from app.engine_client.config import parse_alignment_languages
from app.services.system.system_setting_queries import find_system_setting
from app.services.system.system_settings_service import get_setting
from app.services.system.system_settings_service import set_setting
from app.utils.lite_mode import refuse_on_lite

router = APIRouter()
logger = logging.getLogger(__name__)

# Only runtime-safe, admin-tunable engine settings are exposed here. ``shared_volume_path``
# (the internal cross-stage handoff dir) stays deployment config on EngineConfig.
_KEYS = {
    "boundary_smoothing_enabled": "engine.boundary_smoothing_enabled",
    "boundary_acoustic_recheck_enabled": "engine.boundary_acoustic_recheck_enabled",
    "boundary_acoustic_cosine_margin": "engine.boundary_acoustic_cosine_margin",
    "boundary_acoustic_max_word_dur": "engine.boundary_acoustic_max_word_dur",
    "engine_families": ENGINE_FAMILIES_KEY,
    "forced_alignment_languages": FORCED_ALIGNMENT_LANGUAGES_KEY,
}

_ENV_DEFAULTS: dict[str, Any] = {
    "boundary_smoothing_enabled": ("ENGINE_BOUNDARY_SMOOTHING_ENABLED", True),
    "boundary_acoustic_recheck_enabled": ("ENGINE_BOUNDARY_ACOUSTIC_RECHECK_ENABLED", "false"),
    "boundary_acoustic_cosine_margin": (
        "ENGINE_BOUNDARY_ACOUSTIC_COSINE_MARGIN",
        DEFAULT_BOUNDARY_ACOUSTIC_COSINE_MARGIN,
    ),
    "boundary_acoustic_max_word_dur": (
        "ENGINE_BOUNDARY_ACOUSTIC_MAX_WORD_DUR",
        DEFAULT_BOUNDARY_ACOUSTIC_MAX_WORD_DUR,
    ),
    # No environment variable: the kill switch is set in the admin API only, so a stray
    # variable cannot turn a family off.
    "engine_families": (None, ",".join(DEFAULT_ENGINE_FAMILIES)),
    # Off by default; switched in the admin API only, like the kill switch above.
    "forced_alignment_languages": (None, ""),
}

_BOOL_KEYS = {
    "boundary_smoothing_enabled",
    "boundary_acoustic_recheck_enabled",
}

_FLOAT_KEYS = {"boundary_acoustic_cosine_margin", "boundary_acoustic_max_word_dur"}

_DESCRIPTIONS = {
    "boundary_smoothing_enabled": (
        "Collapse 1-3 word wrong-speaker islands at turn boundaries (issue #193)"
    ),
    "boundary_acoustic_recheck_enabled": (
        "Re-check short absorbed backchannels (yeah/mm-hmm) by voiceprint and reassign "
        "the correct speaker (issue #193, Phase 3)"
    ),
    "boundary_acoustic_cosine_margin": (
        "Minimum voiceprint cosine improvement over the current speaker before a word is "
        "reassigned (higher = more conservative)"
    ),
    "boundary_acoustic_max_word_dur": (
        "Only re-check words at or below this duration in seconds (backchannel length)"
    ),
    "engine_families": (
        "Families ot-engine may serve (parakeet, whisper, external). A family left out is "
        "refused at dispatch, never run elsewhere."
    ),
    "forced_alignment_languages": (
        "Languages whose word times ot-engine re-times by wav2vec2 CTC forced alignment after "
        "transcription (comma separated ISO 639-1 codes); a language not listed keeps "
        "Whisper's own word times."
    ),
}


def _coerce(field: str, raw: str) -> Any:
    """Coerce a stored string value to the field's typed value (bool / float / list / str)."""
    if field == "engine_families":
        from app.services.engine_roles.engine_switch import parse_families

        return sorted(parse_families(raw))
    if field == "forced_alignment_languages":
        return list(parse_alignment_languages(raw))
    if field in _BOOL_KEYS:
        return is_truthy(raw)
    if field in _FLOAT_KEYS:
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(_ENV_DEFAULTS[field][1])
    return raw


def _resolve_setting(db: Session, field: str) -> dict[str, Any]:
    """Return value and source for a single engine setting field."""
    db_key = _KEYS[field]
    env_var, default = _ENV_DEFAULTS[field]

    db_value = get_setting(db, db_key)
    if db_value is not None:
        return {"value": _coerce(field, db_value), "source": "db"}

    env_value = env_raw(env_var) if env_var else None
    if env_value is not None:
        return {"value": _coerce(field, env_value), "source": "env"}

    return {"value": _coerce(field, default), "source": "default"}


class EngineSettingValue(BaseModel):
    """One engine setting's effective value and where it came from."""

    value: Any
    source: Literal["db", "env", "default"]


class EngineSettingsResponse(BaseModel):
    """Every runtime-tunable engine setting."""

    boundary_smoothing_enabled: EngineSettingValue
    boundary_acoustic_recheck_enabled: EngineSettingValue
    boundary_acoustic_cosine_margin: EngineSettingValue
    boundary_acoustic_max_word_dur: EngineSettingValue
    engine_families: EngineSettingValue
    forced_alignment_languages: EngineSettingValue
    forced_alignment_supported_languages: list[str] = Field(
        description="Languages with a pinned alignment model, the ones the setting accepts."
    )


@router.get("", response_model=EngineSettingsResponse)
def get_engine_settings(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> Any:
    """Return current engine settings with source annotation (db / env / default)."""
    return {
        **{field: _resolve_setting(db, field) for field in _KEYS},
        "forced_alignment_supported_languages": list(FORCED_ALIGNMENT_SUPPORTED_LANGUAGES),
    }


class _EngineSettingsUpdate(BaseModel):
    boundary_smoothing_enabled: bool | None = None
    boundary_acoustic_recheck_enabled: bool | None = None
    boundary_acoustic_cosine_margin: float | None = Field(default=None, ge=0.0, le=1.0)
    boundary_acoustic_max_word_dur: float | None = Field(default=None, ge=0.1, le=5.0)
    #: A list of family names, or one comma separated string; an empty list turns all off.
    engine_families: list[str] | str | None = None
    #: ISO 639-1 codes, a list or one comma separated string; an empty list turns it off.
    forced_alignment_languages: list[str] | str | None = None


def _normalise_alignment_languages(raw: list[str] | str) -> str:
    """The stored form of ``forced_alignment_languages``: sorted, lower case, comma separated.

    Raises:
        HTTPException: 422 for a language with no pinned alignment model.
    """
    codes = parse_alignment_languages(raw if isinstance(raw, str) else ",".join(raw))
    unknown = sorted(set(codes) - set(FORCED_ALIGNMENT_SUPPORTED_LANGUAGES))
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=(
                f"No alignment model for {unknown}. "
                f"Valid: {list(FORCED_ALIGNMENT_SUPPORTED_LANGUAGES)}"
            ),
        )
    return ",".join(codes)


def _normalise_families(raw: list[str] | str) -> str:
    """The stored form of ``engine_families``: sorted, lower case, comma separated.

    Raises:
        HTTPException: 422 for a name that is not an engine family.
    """
    parts = raw.split(",") if isinstance(raw, str) else raw
    names = {p.strip().lower() for p in parts if p.strip()}
    unknown = sorted(names - set(ENGINE_FAMILY_NAMES))
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown engine families {unknown}. Valid: {list(ENGINE_FAMILY_NAMES)}",
        )
    return ",".join(sorted(names))


@router.post("/update")
def update_engine_settings(
    body: _EngineSettingsUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> Any:
    """Write one or more engine settings to the DB. Only provided (non-None) fields are saved.

    Lite has no engine (#1228): turning a family on there is 409 ``local_asr_unavailable``.
    Boundary smoothing stays editable there; it applies to any diarized transcript.
    """
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields provided to update")
    if updates.get("engine_families"):
        refuse_on_lite("local_asr_unavailable")
    if "engine_families" in updates:
        updates["engine_families"] = _normalise_families(updates["engine_families"])
    if "forced_alignment_languages" in updates:
        refuse_on_lite("local_asr_unavailable")
        updates["forced_alignment_languages"] = _normalise_alignment_languages(
            updates["forced_alignment_languages"]
        )

    for field, value in updates.items():
        db_key = _KEYS[field]
        set_setting(db, db_key, value, _DESCRIPTIONS[field])
        logger.info("Admin %s set %s = %r", current_user.email, db_key, value)

    return {field: _resolve_setting(db, field) for field in _KEYS}


@router.delete("/{key}", status_code=204)
def reset_engine_setting(
    key: str,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> None:
    """Delete a DB override for the given key, reverting to env var / default."""
    if key not in _KEYS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown engine setting key '{key}'. Valid keys: {sorted(_KEYS)}",
        )
    db_key = _KEYS[key]
    row = find_system_setting(db, db_key)
    if row:
        db.delete(row)
        db.commit()
        logger.info("Admin %s reset engine setting %s to env/default", current_user.email, db_key)


class EngineMetricsStatus(BaseModel):
    """Whether per-worker engine metrics are collected (they are not)."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "metrics_collected": False,
                "workers": {},
                "detail": "Per-worker engine metrics are not collected.",
            }
        }
    )

    metrics_collected: bool
    workers: dict[str, Any]
    detail: str


@router.get(
    "/metrics",
    response_model=EngineMetricsStatus,
    summary="Engine metrics collection status",
    responses={
        401: {"description": "No valid session or token."},
        403: {"description": "The caller is not a super administrator."},
    },
)
def get_engine_metrics(
    current_user: models.User = Depends(get_current_active_superuser),
) -> EngineMetricsStatus:
    """Report whether per-worker engine metrics are collected (they are not).

    This route used to read ``engine:metrics:<hostname>`` hashes from Redis, but no worker
    has ever written them (the publisher was removed as dead code), so it always answered
    ``{}``, which looked like "no worker is reporting" rather than "nothing is collected".
    The answer is now explicit: ``metrics_collected`` is ``false`` and ``workers`` is empty.

    Live worker metrics are Prometheus metrics: the API's ``/metrics`` (queue depth and
    runtime) and each Celery worker's ``WORKER_METRICS_PORT`` listener (per-task counts,
    runtime and queue wait). See Operations > Monitoring. No part of the UI calls this route.
    """
    return EngineMetricsStatus(
        metrics_collected=False,
        workers={},
        detail=(
            "Per-worker engine metrics are not collected. Use the Prometheus endpoints "
            "(API /metrics and the Celery worker WORKER_METRICS_PORT listener)."
        ),
    )
