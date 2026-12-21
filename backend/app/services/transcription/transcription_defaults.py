"""Deployment-wide speech-detection (VAD) defaults, stored as ``transcription.default_vad_*``.

A user's own value wins; where a user has none, or the deployment locks the advanced settings
(``core/locked_settings``), these apply. With nothing stored the coded defaults in
``core/constants.py`` apply, so an untouched deployment behaves exactly as before.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.constants.asr import ASR_FAMILY_DEFAULT_KEY
from app.core.constants.asr import DEFAULT_ASR_FAMILY
from app.core.constants.asr import VALID_ASR_FAMILIES
from app.core.constants.transcription import DEFAULT_VAD_MIN_SILENCE_MS
from app.core.constants.transcription import DEFAULT_VAD_MIN_SPEECH_MS
from app.core.constants.transcription import DEFAULT_VAD_SPEECH_PAD_MS
from app.core.constants.transcription import DEFAULT_VAD_THRESHOLD
from app.core.constants.transcription import DEFAULT_VERBATIM_FILLERS
from app.core.constants.transcription import VERBATIM_FILLERS_KEY
from app.services.system.system_settings_service import get_setting_bool
from app.services.system.system_settings_service import get_settings_map
from app.services.system.system_settings_service import set_setting

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

#: field -> (SystemSettings key, coded default, minimum, maximum). Bounds match the
#: per-user ``TranscriptionSettings`` schema.
VAD_FIELDS: dict[str, tuple[str, float | int, float | int, float | int]] = {
    "vad_threshold": ("transcription.default_vad_threshold", DEFAULT_VAD_THRESHOLD, 0.1, 0.95),
    "vad_min_silence_ms": (
        "transcription.default_vad_min_silence_ms",
        DEFAULT_VAD_MIN_SILENCE_MS,
        100,
        5000,
    ),
    "vad_min_speech_ms": (
        "transcription.default_vad_min_speech_ms",
        DEFAULT_VAD_MIN_SPEECH_MS,
        50,
        5000,
    ),
    "vad_speech_pad_ms": (
        "transcription.default_vad_speech_pad_ms",
        DEFAULT_VAD_SPEECH_PAD_MS,
        0,
        2000,
    ),
}


@dataclass(frozen=True)
class DeploymentVadDefaults:
    """The effective deployment defaults for the four speech-detection values."""

    vad_threshold: float
    vad_min_silence_ms: int
    vad_min_speech_ms: int
    vad_speech_pad_ms: int


def _coerce(field: str, raw: str | None) -> float | int:
    _key, default, low, high = VAD_FIELDS[field]
    if raw is None or raw == "":
        return default
    try:
        value = float(raw) if isinstance(default, float) else int(raw)
    except ValueError:
        return default
    return value if low <= value <= high else default


def get_deployment_vad_defaults(db: Session) -> DeploymentVadDefaults:
    """The effective deployment defaults (stored value, else the coded default)."""
    stored = get_settings_map(db, [meta[0] for meta in VAD_FIELDS.values()])
    values = {field: _coerce(field, stored.get(meta[0])) for field, meta in VAD_FIELDS.items()}
    return DeploymentVadDefaults(
        vad_threshold=float(values["vad_threshold"]),
        vad_min_silence_ms=int(values["vad_min_silence_ms"]),
        vad_min_speech_ms=int(values["vad_min_speech_ms"]),
        vad_speech_pad_ms=int(values["vad_speech_pad_ms"]),
    )


def set_deployment_vad_defaults(
    db: Session, updates: dict[str, float | int]
) -> DeploymentVadDefaults:
    """Store the given fields; every value must be inside its bounds."""
    for field, value in updates.items():
        key, _default, low, high = VAD_FIELDS[field]
        if not low <= value <= high:
            raise ValueError(f"{field} must be between {low} and {high}")
        set_setting(db, key, value, f"Deployment default for {field}")
    return get_deployment_vad_defaults(db)


def get_deployment_asr_family(db: Session) -> str:
    """The deployment's default ASR engine preference (stored value, else ``whisper``)."""
    stored = get_settings_map(db, [ASR_FAMILY_DEFAULT_KEY]).get(ASR_FAMILY_DEFAULT_KEY)
    return stored if stored in VALID_ASR_FAMILIES else DEFAULT_ASR_FAMILY


def set_deployment_asr_family(db: Session, family: str) -> str:
    """Store the deployment default; only a valid preference is accepted."""
    if family not in VALID_ASR_FAMILIES:
        raise ValueError(f"asr_family must be one of {list(VALID_ASR_FAMILIES)}")
    set_setting(db, ASR_FAMILY_DEFAULT_KEY, family, "Deployment default ASR engine preference")
    return get_deployment_asr_family(db)


def effective_asr_family(stored: str | None, db: Session) -> str:
    """A user's stored preference when valid, else the deployment default."""
    return stored if stored in VALID_ASR_FAMILIES else get_deployment_asr_family(db)


def get_deployment_verbatim_fillers(db: Session) -> bool:
    """Whether Parakeet's hesitation sounds are kept (stored value, else filtered)."""
    return get_setting_bool(db, VERBATIM_FILLERS_KEY, DEFAULT_VERBATIM_FILLERS)


def set_deployment_verbatim_fillers(db: Session, verbatim: bool) -> bool:
    """Store the deployment choice between a clean and a verbatim transcript."""
    set_setting(
        db, VERBATIM_FILLERS_KEY, verbatim, "Keep filler words (um, uh) in Parakeet results"
    )
    return get_deployment_verbatim_fillers(db)
