"""
Waveform generation Celery task.

This module provides a standalone Celery task for generating waveform visualization
data that runs on the CPU queue in parallel with GPU transcription tasks.
"""

import logging
import os
from typing import Any

from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.task_policy import TransientTask
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.engine_client import media as engine_media
from app.models.media import MediaFile
from app.services.storage.minio_service import get_internal_presigned_url
from app.tasks.transcription.waveform_peaks import draw_waveform
from app.utils import benchmark_timing

logger = logging.getLogger(__name__)


def _get_storage_path(file_id: int) -> str | None:
    """Get storage path for a media file from database."""
    with session_scope() as db:
        media_file = db.query(MediaFile).filter(MediaFile.id == file_id).first()
        if not media_file:
            logger.error(f"Media file {file_id} not found")
            return None
        if not media_file.storage_path:
            logger.error(f"No storage path for file {file_id}")
            return None
        return str(media_file.storage_path)


def _get_audio_stream_index(file_id: int) -> int | None:
    """The track the user chose for this file (None = the first); read when drawing the original."""
    with session_scope() as db:
        index: int | None = (
            db.query(MediaFile.audio_stream_index).filter(MediaFile.id == file_id).scalar()
        )
        return index


def _save_waveform_data(file_id: int, waveform_data: dict) -> None:
    """Save waveform data to database."""
    with session_scope() as db:
        media_file = get_refreshed_object(db, MediaFile, file_id)
        if media_file:
            media_file.waveform_data = waveform_data
            db.commit()
            logger.info(f"Waveform data saved for file {file_id} - generation complete")


@celery_app.task(
    name="media.generate_waveform",
    base=TransientTask,
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    priority=CPUPriority.PIPELINE_CRITICAL,
)
def generate_waveform_task(
    self: Any,
    file_id: int,
    file_uuid: str,
    task_id: str | None = None,
    local_wav_path: str | None = None,
) -> dict[str, Any]:
    """
    Generate waveform visualization data for a media file.

    This task runs on the CPU queue in parallel with GPU transcription tasks; the engine does
    the work (``Media.Waveform``), so the task only names where the audio is.

    Args:
        file_id: Database ID of the media file
        file_uuid: UUID of the media file
        task_id: Optional upstream pipeline task_id. When provided, waveform
            start/end benchmark markers land in the same Redis hash as the
            rest of the pipeline so the CSV stages reconcile cleanly.
        local_wav_path: The preprocessed 16 kHz WAV on the shared volume, read in place when
            it is still there; otherwise the engine reads the stored original.

    Returns:
        dict: Success status and waveform data info
    """
    benchmark_timing.mark(task_id, "waveform_start")

    try:
        logger.info(f"Starting waveform generation for file {file_id} ({file_uuid})")
        waveform_data = _draw(file_id, local_wav_path)
        if not waveform_data:
            logger.warning(f"Failed to generate waveform data for file {file_id}")
            return {"success": False, "error": "Waveform generation returned no data"}

        _save_waveform_data(file_id, waveform_data)
        return {"success": True, "file_id": file_id, "resolutions": len(waveform_data)}

    except Exception as e:
        logger.error(f"Unexpected error in waveform generation: {e}", exc_info=True)
        try:
            raise self.retry(exc=e)
        except self.MaxRetriesExceededError:
            logger.error(f"Max retries exceeded for waveform generation: {file_id}")
            return {"success": False, "error": "Max retries exceeded"}

    finally:
        benchmark_timing.mark(task_id, "waveform_end")


def _draw(file_id: int, local_wav_path: str | None) -> dict[str, Any] | None:
    """The waveform of a file: from the shared-volume WAV when there is one, else the original."""
    if local_wav_path and os.path.exists(local_wav_path):
        # The WAV is the chosen track already: the engine reads its first (only) stream.
        return draw_waveform(engine_media.scratch_source(local_wav_path), audio_stream_index=None)
    storage_path = _get_storage_path(file_id)
    if not storage_path:
        return None
    return draw_waveform(
        engine_media.presigned_source(get_internal_presigned_url(storage_path, expires=3600)),
        audio_stream_index=_get_audio_stream_index(file_id),
    )
