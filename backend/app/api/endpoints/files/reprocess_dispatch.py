"""Dispatching the Celery work a reprocess starts (full pipeline or selected stages)."""

import logging
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.core.env import env_bool
from app.core.pipeline_stages import MEDIA_REQUIRING_STAGES
from app.core.pipeline_stages import ReprocessStage
from app.services.files.file_route_queries import get_file_by_public_uuid
from app.services.transcription.stage_dispatch import dispatch_task_by_name

logger = logging.getLogger(__name__)


def start_reprocessing_task(
    file_uuid: str,
    downstream_tasks: list[str] | None = None,
    whisper_model: str | None = None,
    user_id: int | None = None,
    db: Session | None = None,
    disable_diarization: bool | None = None,
    source_language: str | None = None,
) -> None:
    """Start the background reprocessing task.

    The transcription pipeline auto-resolves the correct queue based on the user's
    active ASR provider (cloud-asr for cloud providers, gpu for local).

    Args:
        file_uuid: UUID of the media file to reprocess
        downstream_tasks: Optional list of downstream pipeline stage names to run after transcription
        whisper_model: Optional Whisper model override for this transcription
        source_language: Language forced for this run (``None`` = the user's setting)
        user_id: Unused (kept for backward compatibility)
        db: Unused (kept for backward compatibility)
        disable_diarization: Skip speaker diarization for this run when true.
    """
    if not env_bool("SKIP_CELERY"):
        # Dispatch 3-stage pipeline chain: CPU preprocess → GPU transcribe → CPU postprocess
        # Queue routing is auto-resolved inside dispatch_transcription_pipeline
        from app.tasks.transcription import dispatch_transcription_pipeline

        dispatch_transcription_pipeline(
            file_uuid=file_uuid,
            downstream_tasks=downstream_tasks,
            # False must reach the pipeline as "not asked": the bool is mapped to
            # diarization_source "provider" there, which would override the user's choice.
            disable_diarization=True if disable_diarization else None,
            whisper_model=whisper_model,
            source_language=source_language,
        )
    else:
        logger.info("Skipping Celery task in test environment")


def _dispatch_manual_rediarize(
    file_uuid: str,
    owner_id: int,
    *,
    downstream_tasks: list[str] | None,
    db: Session,
) -> None:
    """Re-run speaker detection with the owner's CURRENT choice (plan decision Q9).

    The post stage runs the plan's detector: pyannote.ai on ``cloud-asr``, otherwise this
    server's engine on ``gpu_preferred_queue()`` (a transcription vendor's own speakers, or
    "off", cannot be re-run after the fact, so they mean this server). A choice that cannot
    run (no pyannote.ai key) fails the task with its fixed sentence rather than silently
    running something else; this server's engine on lite is refused earlier, by
    :func:`refuse_unrunnable_rerun`, and ``post_stage_queue`` refuses it again here.
    """
    from app.core.config import settings
    from app.legal.processing_gate import require_processing_allowed_for_file
    from app.services.transcription.pipeline_plan import post_stage_engine
    from app.services.transcription.pipeline_plan import post_stage_queue
    from app.services.transcription.pipeline_plan_inputs import plan_for_user
    from app.tasks.diarization.rediarize_task import rediarize_task

    # The file OWNER's choice and credential: the task detects speakers with them.
    # This publish does not go through dispatch_transcription_pipeline, so it does not
    # reach _run_pre_dispatch_gate: the legal processing gate is checked here explicitly.
    media_file = get_file_by_public_uuid(db, file_uuid)
    if media_file is not None:
        require_processing_allowed_for_file(db, media_file)
    plan = plan_for_user(db, owner_id)
    engine = post_stage_engine(plan.diarization.engine)
    rediarize_task.apply_async(
        args=[file_uuid],
        kwargs={
            "downstream_tasks": downstream_tasks,
            "engine": engine,
            "diarizer_config_uuid": plan.diarization.config_uuid,
        },
        queue=post_stage_queue(engine, str(settings.DEPLOYMENT_MODE)),
    )


def dispatch_selective_tasks(
    file_uuid: str,
    stages: Sequence[str],
    file_id: int | None = None,
    user_id: int | None = None,
    whisper_model: str | None = None,
    disable_diarization: bool = False,
    owner_id: int | None = None,
    source_language: str | None = None,
    *,
    db: Session,
) -> None:
    """Dispatch Celery tasks for selected pipeline stages.

    Args:
        file_uuid: File UUID string.
        stages: List of pipeline stage names to dispatch.
        file_id: Internal file ID (passed to tasks that need it).
        user_id: Owner user ID (passed to tasks that need it).
        whisper_model: Optional Whisper model override for transcription.
        disable_diarization: Skip diarization; honoured by the transcription stage only.
        source_language: Language forced for the transcription stage.
        owner_id: The file owner, whose speaker-detection choice a re-diarize runs with.
        db: The caller's (the request's) session.
    """
    if env_bool("SKIP_CELERY"):
        logger.info("Skipping Celery tasks in test environment")
        return

    if ReprocessStage.TRANSCRIPTION in stages:
        # Transcription subsumes rediarize
        downstream = [s for s in stages if s not in MEDIA_REQUIRING_STAGES]
        start_reprocessing_task(
            file_uuid,
            downstream_tasks=downstream if downstream else None,
            whisper_model=whisper_model,
            user_id=user_id,
            disable_diarization=disable_diarization,
            source_language=source_language,
        )
    elif ReprocessStage.REDIARIZE in stages:
        other_stages = [s for s in stages if s != ReprocessStage.REDIARIZE]
        if owner_id is None:
            raise ValueError("re-diarizing needs the file owner's id")
        _dispatch_manual_rediarize(
            file_uuid,
            owner_id,
            downstream_tasks=other_stages if other_stages else None,
            db=db,
        )
    else:
        # Pure downstream tasks - dispatch each directly
        for stage in stages:
            dispatch_task_by_name(stage, file_uuid, file_id=file_id, user_id=user_id, db=db)
