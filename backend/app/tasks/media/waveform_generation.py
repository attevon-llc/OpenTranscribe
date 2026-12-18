"""Waveform generation Celery task.

One task, ``media.generate_waveform_data``, draws waveform visualisation data on the CPU queue:
for every eligible file (the bulk backfill and the API's on-demand request) or, when the
pipeline names ``file_id``, for that one file. The engine does the drawing
(``Media.Waveform``); the task only names where the audio is.
"""

import logging
from pathlib import Path
from typing import Any

from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.task_policy import TRANSIENT_EXCEPTIONS
from app.core.task_policy import TransientTask
from app.db.session_utils import session_scope
from app.engine_client import media as engine_media
from app.services.media import media_task_queries as media_queries
from app.services.storage.presigned import get_internal_presigned_url
from app.tasks.transcription.waveform_peaks import draw_waveform
from app.utils import benchmark_timing

logger = logging.getLogger(__name__)


@celery_app.task(
    bind=True,
    name="media.generate_waveform_data",
    base=TransientTask,
    priority=CPUPriority.PIPELINE_CRITICAL,
)
def generate_waveform_data_task(
    self: Any,
    file_uuid: str | None = None,
    skip_existing: bool = True,
    file_id: int | None = None,
    task_id: str | None = None,
    local_wav_path: str | None = None,
) -> dict[str, Any]:
    """Generate waveform data for media files.

    Args:
        self: The bound Celery task instance.
        file_uuid: Specific file UUID to process, or None to process all eligible files
        skip_existing: Skip files that already have waveform data
        file_id: The pipeline's file, still processing: drawn whatever its status, the
            eligibility filter and ``skip_existing`` do not apply.
        task_id: Upstream pipeline task id, so the waveform start/end benchmark markers land in
            the same Redis hash as the rest of the pipeline.
        local_wav_path: The preprocessed 16 kHz WAV on the shared volume, read in place when it
            is still there; otherwise the engine reads the stored original.

    Raises:
        Exception: A transient storage, network or database error of a run aimed at one file,
            so the task policy retries it.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    benchmark_timing.mark(task_id, "waveform_start")
    targeted = file_id is not None or file_uuid is not None
    try:
        with session_scope() as db:
            if file_id is not None:
                target = media_queries.waveform_target(db, file_id)
                files_to_process = [target] if target is not None else []
            else:
                if file_uuid:
                    file_id = get_file_by_uuid(db, file_uuid).id
                files_to_process = media_queries.waveform_candidates(
                    db, file_id=file_id, skip_existing=skip_existing
                )

            logger.info(f"Found {len(files_to_process)} files to process for waveform generation")

            if not files_to_process:
                return {
                    "status": "success",
                    "message": "No files need waveform generation",
                    "processed": 0,
                }

        processed_count = 0
        error_count = 0

        for media_file in files_to_process:
            try:
                result = _generate_waveform_for_file(
                    media_file.id,
                    media_file.storage_path,
                    media_file.filename,
                    local_wav_path=local_wav_path,
                    raise_transient=targeted,
                )
                if result:
                    processed_count += 1
                    logger.info(
                        f"Generated waveform for file {media_file.id}: {media_file.filename}"
                    )
                else:
                    error_count += 1
                    logger.warning(
                        f"Failed to generate waveform for file {media_file.id}: {media_file.filename}"
                    )

            except TRANSIENT_EXCEPTIONS:
                raise
            except Exception:
                # Per-file isolation: counted in `errors`, the batch carries on.
                error_count += 1
                logger.exception(f"Error processing file {media_file.id}")

        logger.info(
            f"Waveform generation completed: {processed_count} processed, {error_count} errors"
        )
        return {
            "status": "success",
            "processed": processed_count,
            "errors": error_count,
            "total": len(files_to_process),
        }

    except TRANSIENT_EXCEPTIONS:
        if targeted:
            raise
        logger.exception("Error in waveform generation task")
        return {"status": "error", "message": "transient error"}
    except Exception as e:
        logger.exception("Error in waveform generation task")
        return {"status": "error", "message": str(e)}
    finally:
        benchmark_timing.mark(task_id, "waveform_end")


def save_waveform_data(file_id: int, waveform_data: dict[str, Any]) -> bool:
    """Store a drawn waveform in its own short session; ``False`` when the file is gone."""
    with session_scope() as db:
        stored = media_queries.set_waveform_data(db, file_id, waveform_data)
        db.commit()
    if stored:
        logger.info(f"Waveform data saved for file {file_id} - generation complete")
    return stored


def _generate_waveform_for_file(
    file_id: int,
    storage_path: str,
    filename: str,
    *,
    local_wav_path: str | None = None,
    raise_transient: bool = False,
) -> bool:
    """Generate waveform data for a single file.

    Args:
        file_id: Database ID of the file
        storage_path: MinIO storage path
        filename: Original filename for logging
        local_wav_path: The shared-volume WAV to read in place, when it is still there
        raise_transient: Re-raise a transient error so the task retries, instead of counting it

    Returns:
        True if successful, False otherwise
    """
    try:
        if local_wav_path and Path(local_wav_path).exists():
            # The WAV is the chosen track already: the engine reads its first (only) stream.
            waveform_data = draw_waveform(
                engine_media.scratch_source(local_wav_path), audio_stream_index=None
            )
        else:
            with session_scope() as db:
                audio_stream_index = media_queries.audio_stream_index(db, file_id)
            waveform_data = draw_waveform(
                engine_media.presigned_source(
                    get_internal_presigned_url(storage_path, expires=3600)
                ),
                audio_stream_index=audio_stream_index,
            )
        if not waveform_data:
            return False
        return save_waveform_data(file_id, waveform_data)

    except TRANSIENT_EXCEPTIONS:
        if raise_transient:
            raise
        logger.exception(f"Error generating waveform for file {file_id} ({filename})")
        return False
    except Exception:
        # The caller counts False as an error; the traceback is what tells an operator why.
        logger.exception(f"Error generating waveform for file {file_id} ({filename})")
        return False


def trigger_waveform_generation(file_uuid: str | None = None, skip_existing: bool = True) -> str:
    """Trigger waveform generation task.

    Args:
        file_uuid: Specific file UUID to process, or None for all files
        skip_existing: Skip files that already have waveform data
    """
    task = generate_waveform_data_task.delay(file_uuid=file_uuid, skip_existing=skip_existing)
    logger.info(f"Triggered waveform generation task: {task.id}")
    task_id: str = task.id
    return task_id
