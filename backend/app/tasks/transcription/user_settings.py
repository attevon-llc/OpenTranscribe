"""Per-user transcription preferences read from ``UserSetting`` rows.

Per-file overrides supplied at dispatch time win over these values; see
``app/services/CLAUDE.md``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.services.accounts.user_setting_queries import list_user_settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _get_user_language_settings(db: Session, user_id: int) -> dict:
    """
    Retrieve user's language settings from the database.

    Args:
        db: Database session
        user_id: ID of the user

    Returns:
        Dict with source_language and translate_to_english keys
    """
    from app.core.languages import DEFAULT_SOURCE_LANGUAGE

    user_settings = list_user_settings(
        db,
        user_id,
        [
            "transcription_source_language",
            "transcription_translate_to_english",
        ],
    )

    # A NULL value means "not set": the default below applies.
    settings_map = {
        s.setting_key: s.setting_value for s in user_settings if s.setting_value is not None
    }

    return {
        "source_language": settings_map.get(
            "transcription_source_language", DEFAULT_SOURCE_LANGUAGE
        ),
        "translate_to_english": settings_map.get(
            "transcription_translate_to_english", "false"
        ).lower()
        == "true",
    }


def _get_user_transcription_settings(db: Session, user_id: int) -> dict:
    """Retrieve user's transcription tuning settings from the database."""
    from app.core.constants.transcription import DEFAULT_HALLUCINATION_SILENCE_THRESHOLD
    from app.core.constants.transcription import DEFAULT_REPETITION_PENALTY
    from app.services.transcription.transcription_defaults import effective_asr_family
    from app.services.transcription.transcription_defaults import get_deployment_vad_defaults

    setting_keys = [
        "transcription_vad_threshold",
        "transcription_vad_min_silence_ms",
        "transcription_vad_min_speech_ms",
        "transcription_vad_speech_pad_ms",
        "transcription_hallucination_silence_threshold",
        "transcription_repetition_penalty",
        "transcription_asr_family",
    ]
    user_settings = list_user_settings(db, user_id, setting_keys)
    # Values the deployment has locked (issue #1109) fall back to the defaults below,
    # including ones the user stored before the lock.
    from app.core.locked_settings import locked_transcription_db_keys

    locked_keys = locked_transcription_db_keys()
    settings_map = {
        s.setting_key: s.setting_value
        for s in user_settings
        if s.setting_key not in locked_keys and s.setting_value is not None
    }

    deployment = get_deployment_vad_defaults(db)
    hal_raw = settings_map.get("transcription_hallucination_silence_threshold", "")
    hal_value = float(hal_raw) if hal_raw else DEFAULT_HALLUCINATION_SILENCE_THRESHOLD

    return {
        "vad_threshold": float(
            settings_map.get("transcription_vad_threshold", str(deployment.vad_threshold))
        ),
        "vad_min_silence_ms": int(
            settings_map.get("transcription_vad_min_silence_ms", str(deployment.vad_min_silence_ms))
        ),
        "vad_min_speech_ms": int(
            settings_map.get("transcription_vad_min_speech_ms", str(deployment.vad_min_speech_ms))
        ),
        "vad_speech_pad_ms": int(
            settings_map.get("transcription_vad_speech_pad_ms", str(deployment.vad_speech_pad_ms))
        ),
        "hallucination_silence_threshold": hal_value,
        "repetition_penalty": float(
            settings_map.get("transcription_repetition_penalty", str(DEFAULT_REPETITION_PENALTY))
        ),
        "asr_family": effective_asr_family(settings_map.get("transcription_asr_family"), db),
    }


def load_vocabulary_terms(db: Session, user_id: int, file_id: int) -> list[str]:
    """Active custom vocabulary for a file, in the file's tenant.

    The owner's terms stamped with the file's organization (none = personal) plus
    the owner-less terms visible there — never the owner's terms from another
    tenant. Community edition: nothing is stamped, so this is the owner's terms
    plus the system terms, as before.
    """
    from app.services.transcription.pipeline_run_queries import active_vocabulary_terms
    from app.services.transcription.pipeline_run_queries import file_organization_id

    return active_vocabulary_terms(db, user_id, file_organization_id(db, file_id))
