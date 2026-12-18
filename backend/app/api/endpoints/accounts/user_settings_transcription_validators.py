"""Validators for transcription settings updates."""

from typing import Any

from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session

from app.core.constants.diarization import DEFAULT_DIARIZATION_SOURCE
from app.core.languages import LLM_OUTPUT_LANGUAGES
from app.core.languages import WHISPER_LANGUAGES
from app.services.accounts.user_setting_queries import user_setting_values


def _validate_source_language(language: str | None) -> None:
    """
    Validate source_language value against supported Whisper languages.

    Args:
        language: The language code to validate (or None to skip)

    Raises:
        HTTPException: If language is not in WHISPER_LANGUAGES
    """
    if language is not None and language not in WHISPER_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail="source_language must be a valid ISO 639-1 code or 'auto'. See available_source_languages in system defaults.",
        )


def _validate_llm_output_language(language: str | None) -> None:
    """
    Validate llm_output_language value against supported LLM output languages.

    Args:
        language: The language code to validate (or None to skip)

    Raises:
        HTTPException: If language is not in LLM_OUTPUT_LANGUAGES
    """
    if language is not None and language not in LLM_OUTPUT_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"llm_output_language must be one of: {list(LLM_OUTPUT_LANGUAGES.keys())}",
        )


def _refuse_unusable_speaker_selection(
    request: Request, db: Session, user_id: int, update_data: dict[str, Any]
) -> None:
    """409 a NEW speaker-detection choice the pipeline plan cannot run (issue #1224).

    The plan is resolved on the would-be state (stored settings with this update applied),
    so every rule lives in ``services/pipeline_plan`` and none is restated here. The
    response carries the stable ``code`` and its fixed sentence, never exception text.

    Only a change is refused: the settings form re-sends every field on save, and a
    selection stored earlier (e.g. pyannote.ai before #1204 required a key) must not make
    the user's other settings unsaveable. A stored selection's problems are reported by
    ``GET /user-settings/pipeline`` and per file by the pipeline instead.
    """
    from app.services.transcription.pipeline_plan_inputs import DIARIZER_CONFIG_KEY
    from app.services.transcription.pipeline_plan_inputs import SOURCE_KEY
    from app.services.transcription.pipeline_plan_inputs import plan_for_user

    stored = user_setting_values(db, user_id, [SOURCE_KEY, DIARIZER_CONFIG_KEY])
    stored_source = stored.get(SOURCE_KEY, DEFAULT_DIARIZATION_SOURCE)
    source = str(update_data.get("diarization_source", stored_source))
    config_uuid = (
        str(update_data["diarization_asr_config_uuid"])
        if update_data.get("diarization_asr_config_uuid") is not None
        else stored.get(DIARIZER_CONFIG_KEY)
    )
    changed = source != stored_source or (
        source == "asr_config" and config_uuid != stored.get(DIARIZER_CONFIG_KEY)
    )
    if not changed:
        return
    plan = plan_for_user(
        db,
        user_id,
        request=request,
        diarization_source=source,
        diarization_asr_config_uuid=config_uuid,
    )
    refused = [issue for issue in plan.blocking() if issue.step == "diarization"]
    if refused:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": refused[0].code, "message": refused[0].message},
        )
