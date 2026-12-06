"""Admin API endpoints for DB-backed engine settings and Redis-backed metrics."""

from __future__ import annotations

import logging
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import Field
from sqlalchemy.orm import Session

from app import models

# Deployment configuration is the super_admin tier: this router
# changes the transcription engine and GPU topology.
from app.api.endpoints.auth import get_current_active_superuser
from app.core.constants import DEFAULT_ENGINE_FAMILIES
from app.core.constants import DEFAULT_ENGINE_PIPELINE_BACKEND
from app.core.constants import ENGINE_FAMILIES_KEY
from app.core.constants import ENGINE_FAMILY_NAMES
from app.core.constants import ENGINE_PIPELINE_BACKEND_ENGINE
from app.core.constants import ENGINE_PIPELINE_BACKEND_KEY
from app.core.constants import FORCED_ALIGNMENT_LANGUAGES_KEY
from app.core.constants import FORCED_ALIGNMENT_SUPPORTED_LANGUAGES
from app.core.env import env_raw
from app.core.env import is_truthy
from app.db.base import get_db
from app.services.system_setting_queries import find_system_setting
from app.services.system_settings_service import get_setting
from app.services.system_settings_service import set_setting
from app.transcription.engine.config import DEFAULT_BOUNDARY_ACOUSTIC_COSINE_MARGIN
from app.transcription.engine.config import DEFAULT_BOUNDARY_ACOUSTIC_MAX_WORD_DUR
from app.transcription.engine.config import DEFAULT_DIARIZER_BACKEND
from app.transcription.engine.config import DEFAULT_TRANSCRIBER_BACKEND
from app.transcription.engine.config import parse_alignment_languages
from app.utils.lite_mode import refuse_on_lite

router = APIRouter()
logger = logging.getLogger(__name__)

# Only runtime-safe, admin-tunable engine settings are exposed here. Deployment/infra
# settings (gpu_split — needs the --profile gpu-split worker containers; precompute_vad —
# unimplemented Phase-3a stub; shared_volume_path — internal cross-stage handoff dir) are
# intentionally NOT surfaced in the UI; they remain env/deployment config on EngineConfig.
_KEYS = {
    "transcriber_backend": "engine.transcriber_backend",
    "diarizer_backend": "engine.diarizer_backend",
    "diarizer_require_sidecar": "engine.diarizer_require_sidecar",
    "boundary_smoothing_enabled": "engine.boundary_smoothing_enabled",
    "boundary_acoustic_recheck_enabled": "engine.boundary_acoustic_recheck_enabled",
    "boundary_acoustic_cosine_margin": "engine.boundary_acoustic_cosine_margin",
    "boundary_acoustic_max_word_dur": "engine.boundary_acoustic_max_word_dur",
    "pipeline_backend": ENGINE_PIPELINE_BACKEND_KEY,
    "engine_families": ENGINE_FAMILIES_KEY,
    "forced_alignment_languages": FORCED_ALIGNMENT_LANGUAGES_KEY,
}

_ENV_DEFAULTS: dict[str, Any] = {
    "transcriber_backend": ("ENGINE_TRANSCRIBER_BACKEND", DEFAULT_TRANSCRIBER_BACKEND),
    "diarizer_backend": ("ENGINE_DIARIZER_BACKEND", DEFAULT_DIARIZER_BACKEND),
    "diarizer_require_sidecar": ("ENGINE_DIARIZER_REQUIRE_SIDECAR", False),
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
    # No environment variable: these two are switched in the admin API, and the engine path is
    # opt-in (plan section 8), so a stray variable must not flip a deployment.
    "pipeline_backend": (None, DEFAULT_ENGINE_PIPELINE_BACKEND),
    "engine_families": (None, ",".join(DEFAULT_ENGINE_FAMILIES)),
    # Off by default; switched in the admin API only, like the two above.
    "forced_alignment_languages": (None, ""),
}

_BOOL_KEYS = {
    "diarizer_require_sidecar",
    "boundary_smoothing_enabled",
    "boundary_acoustic_recheck_enabled",
}

_FLOAT_KEYS = {"boundary_acoustic_cosine_margin", "boundary_acoustic_max_word_dur"}

_DESCRIPTIONS = {
    "transcriber_backend": "Transcription backend (faster_whisper; others are refused until #366)",
    "diarizer_backend": (
        "Speaker diarization backend (native | pyannote) — native (diar-native, "
        "Rust/speakrs) is primary; pyannote is the explicit failover, also used "
        "automatically whenever the native sidecar is unreachable"
    ),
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
    "pipeline_backend": (
        "Which pipeline serves a family: python (the Celery GPU task) or engine (ot-engine, "
        "which every deployment runs)."
    ),
    "engine_families": (
        "Families ot-engine serves when pipeline_backend is engine (parakeet, whisper, "
        "external); a family not listed runs on the Python path."
    ),
    "forced_alignment_languages": (
        "Languages whose word times ot-engine re-times by wav2vec2 CTC forced alignment after "
        "transcription (comma separated ISO 639-1 codes); a language not listed keeps "
        "Whisper's own word times."
    ),
    "diarizer_require_sidecar": (
        "Fail (and retry, issue #656) instead of silently falling back to PyAnnote when the "
        "diar-native sidecar cannot serve. Default off reproduces today's silent fallback; "
        "only meaningful when diarizer_backend=native."
    ),
}


def _coerce(field: str, raw: str) -> Any:
    """Coerce a stored string value to the field's typed value (bool / float / list / str)."""
    if field == "engine_families":
        from app.services.engine_switch import parse_families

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
    """Every runtime-tunable engine setting, plus a read-only look at the diarization sidecar."""

    transcriber_backend: EngineSettingValue
    diarizer_backend: EngineSettingValue
    diarizer_require_sidecar: EngineSettingValue
    boundary_smoothing_enabled: EngineSettingValue
    boundary_acoustic_recheck_enabled: EngineSettingValue
    boundary_acoustic_cosine_margin: EngineSettingValue
    boundary_acoustic_max_word_dur: EngineSettingValue
    pipeline_backend: EngineSettingValue
    engine_families: EngineSettingValue
    forced_alignment_languages: EngineSettingValue
    forced_alignment_supported_languages: list[str] = Field(
        description="Languages with a pinned alignment model, the ones the setting accepts."
    )
    diarizer_sidecar_status: Literal["reachable", "unreachable", "unknown"] = Field(
        description=(
            "Whether the diar-native sidecar can serve right now, from the cached readiness "
            "probe. 'unknown' when the probe itself could not run."
        )
    )


def _sidecar_status() -> Literal["reachable", "unreachable", "unknown"]:
    """Read-only sidecar state for the admin UI; never raises and never echoes failure text."""
    try:
        from app.transcription.diar_sidecar_status import sidecar_ready

        return "reachable" if sidecar_ready() else "unreachable"
    except (ImportError, OSError, ValueError) as exc:
        logger.warning(
            "Diarizer sidecar status probe failed (%s)", type(exc).__name__, exc_info=True
        )
        return "unknown"


@router.get("", response_model=EngineSettingsResponse)
def get_engine_settings(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_active_superuser),
) -> Any:
    """Return current engine settings with source annotation (db / env / default)."""
    return {
        **{field: _resolve_setting(db, field) for field in _KEYS},
        "forced_alignment_supported_languages": list(FORCED_ALIGNMENT_SUPPORTED_LANGUAGES),
        "diarizer_sidecar_status": _sidecar_status(),
    }


class _EngineSettingsUpdate(BaseModel):
    transcriber_backend: str | None = None
    diarizer_backend: str | None = None
    diarizer_require_sidecar: bool | None = None
    boundary_smoothing_enabled: bool | None = None
    boundary_acoustic_recheck_enabled: bool | None = None
    boundary_acoustic_cosine_margin: float | None = Field(default=None, ge=0.0, le=1.0)
    boundary_acoustic_max_word_dur: float | None = Field(default=None, ge=0.1, le=5.0)
    pipeline_backend: Literal["python", "engine"] | None = None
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

    Lite has no local transcription or speaker detection engine (#1228): choosing one is
    409 ``local_asr_unavailable`` / ``local_diarization_unavailable``. Boundary smoothing
    stays editable there; it applies to any diarized transcript.
    """
    updates = body.model_dump(exclude_none=True)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields provided to update")
    if "transcriber_backend" in updates:
        refuse_on_lite("local_asr_unavailable")
    if {"diarizer_backend", "diarizer_require_sidecar"} & updates.keys():
        refuse_on_lite("local_diarization_unavailable")
    if updates.get("pipeline_backend") == ENGINE_PIPELINE_BACKEND_ENGINE or updates.get(
        "engine_families"
    ):
        refuse_on_lite("local_asr_unavailable")
    if "engine_families" in updates:
        updates["engine_families"] = _normalise_families(updates["engine_families"])
    if "forced_alignment_languages" in updates:
        refuse_on_lite("local_asr_unavailable")
        updates["forced_alignment_languages"] = _normalise_alignment_languages(
            updates["forced_alignment_languages"]
        )

    if "transcriber_backend" in updates:
        # Only the default is wired (the setting is logged, not routed, until #366), so a
        # stored alternative would claim a choice the engine never honours.
        value = updates["transcriber_backend"]
        if value.lower() != DEFAULT_TRANSCRIBER_BACKEND:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"transcriber_backend '{value}' is not selectable yet: the engine "
                    f"always runs '{DEFAULT_TRANSCRIBER_BACKEND}' until alternative "
                    "transcribers are wired (issue #366)."
                ),
            )
        updates["transcriber_backend"] = value.lower()

    if "diarizer_backend" in updates:
        from app.transcription.engine.backends import VALID_DIARIZER_BACKENDS

        value = updates["diarizer_backend"]
        if value.lower() not in VALID_DIARIZER_BACKENDS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Unknown diarizer_backend '{value}'. "
                    f"Valid values: {sorted(VALID_DIARIZER_BACKENDS)}"
                ),
            )
        updates["diarizer_backend"] = value.lower()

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


@router.get("/metrics")
def get_engine_metrics(
    current_user: models.User = Depends(get_current_active_superuser),
) -> Any:
    """Report whether per-worker engine metrics are collected (they are not).

    This route used to read ``engine:metrics:<hostname>`` hashes from Redis, but no worker
    has ever written them (the publisher was removed as dead code), so it always answered
    ``{}``, which looked like "no worker is reporting" rather than "nothing is collected".
    The answer is now explicit: ``metrics_collected`` is ``false`` and ``workers`` is empty.

    Live worker metrics are Prometheus metrics: the API's ``/metrics`` (queue depth and
    runtime) and each Celery worker's ``WORKER_METRICS_PORT`` listener (per-task counts,
    runtime and queue wait). See Operations > Monitoring. No part of the UI calls this route.
    """
    return {
        "metrics_collected": False,
        "workers": {},
        "detail": (
            "Per-worker engine metrics are not collected. Use the Prometheus endpoints "
            "(API /metrics and the Celery worker WORKER_METRICS_PORT listener)."
        ),
    }
