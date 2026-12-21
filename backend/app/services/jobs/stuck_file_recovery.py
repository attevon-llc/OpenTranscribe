"""Detection and recovery of media files stuck in processing, pending, error or orphaned."""

import contextlib
import logging
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from celery.result import AsyncResult
from kombu.exceptions import OperationalError as KombuOperationalError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.env import env_bool
from app.db.session_utils import get_refreshed_object
from app.models.media import MediaFile
from app.services.files.file_status import set_media_file_status
from app.services.jobs import file_job_queries
from app.services.jobs.file_retry import reset_file_for_retry
from app.services.jobs.task_cancel import cancel_active_task
from app.services.system import system_settings_service
from app.services.takedown.takedown_processing_hold import is_under_takedown
from app.services.takedown.takedown_refusal import FileUnderTakedownError
from app.services.transcripts.transcript_segment_queries import file_has_transcript
from app.utils.error_classification import ErrorCategory

_LEGAL_REFUSAL_CATEGORY = ErrorCategory.LEGAL_ACCEPTANCE_REQUIRED.value

logger = logging.getLogger(__name__)

#: Celery states of the active task that mean nothing is running for the file any more.
_STUCK_STATES = frozenset({"FAILURE", "REVOKED", "RETRY"})


def _candidates(
    db: Session, stuck_threshold_hours: float, file_id: int | None = None
) -> list[MediaFile]:
    """Files that may be stuck, or the one named: what both the scan and the one-file read use."""
    threshold_time = datetime.now(UTC) - timedelta(hours=stuck_threshold_hours)
    return file_job_queries.stuck_file_candidates(
        db, threshold_time, _LEGAL_REFUSAL_CATEGORY, file_id
    )


def celery_task_state(file: MediaFile) -> str | None:
    """Celery's state of the file's active task; None when there is no task or no answer."""
    active_task_id = file.active_task_id
    if not active_task_id:
        return None
    try:
        task_result = AsyncResult(str(active_task_id))
        return str(task_result.state)
    except (RedisError, KombuOperationalError) as e:
        logger.warning(f"Could not check task status for {active_task_id}: {e}", exc_info=True)
        return None


def _has_transcript(db: Session, file_id: int) -> bool:
    return file_has_transcript(db, file_id)


def is_stuck_state(
    file: MediaFile, state: str | None, transcribed: Callable[[MediaFile], bool]
) -> bool:
    """Whether a retry-eligible candidate is stuck, given Celery's ``state`` of its active task.

    The single rule the recovery scan and the paged listing share. ``transcribed`` is asked only
    when the task SUCCEEDED, so a caller pays for that read (or its repair) only then.
    """
    if not file.active_task_id:
        return True
    if state is None or state in _STUCK_STATES:
        return True
    # SUCCESS of whatever task last made a row is not a transcript: several return a plain dict
    # on cancel, supersede or error. Recovery takes it.
    return state == "SUCCESS" and not transcribed(file)


def _retry_exhausted(db: Session, file: MediaFile) -> bool:
    return file.status == FileStatus.ERROR and not system_settings_service.should_retry_file(
        db, int(file.retry_count or 0)
    )


def check_for_stuck_files(
    db: Session, stuck_threshold_hours: float = 2.0, *, repair: bool = True
) -> list[int]:
    """Find files that appear to be stuck in processing or pending; repair finished ones.

    Uses a single SQL query with OR conditions instead of 4 separate queries,
    and loads only the columns needed for the Celery status check. With ``repair`` (the default) a
    file whose task SUCCEEDED and whose transcript exists is marked COMPLETED here (and commits);
    the read-only one-file form is :func:`is_file_stuck`.

    Args:
        db: Database session
        stuck_threshold_hours: Hours (float) after which a file is considered stuck
        repair: When False the scan only reads: a finished file with a transcript is left as it is
            and not listed, instead of being marked COMPLETED (what a GET must use).

    Returns:
        List of file IDs that appear stuck
    """

    def finished(file: MediaFile) -> bool:
        return _promoted(db, file) if repair else _has_transcript(db, int(file.id))

    stuck_file_ids: list[int] = []
    for file in _candidates(db, stuck_threshold_hours):
        if _retry_exhausted(db, file):
            continue
        if is_stuck_state(file, celery_task_state(file), finished):
            stuck_file_ids.append(int(file.id))

    return stuck_file_ids


def _promoted(db: Session, file: MediaFile) -> bool:
    """:func:`_promote_if_transcribed`, with a failed write read as "not promoted" (stuck)."""
    try:
        return _promote_if_transcribed(db, file)
    except SQLAlchemyError:
        db.rollback()
        logger.warning("Could not mark file %s completed", file.id, exc_info=True)
        return False


def _promote_if_transcribed(db: Session, file: MediaFile) -> bool:
    """Mark ``file`` COMPLETED when its task succeeded AND its transcript exists; commits.

    The write goes through ``apply_processing_status`` so a file under takedown keeps showing
    QUARANTINED. Returns False, changing nothing, when there is no transcript.
    """
    from app.services.takedown.takedown_service import apply_processing_status

    if not _has_transcript(db, int(file.id)):
        return False
    apply_processing_status(file, FileStatus.COMPLETED)
    file.active_task_id = None
    file.task_started_at = None
    db.commit()
    return True


def _start_transcription_task(file_uuid: str, file_id: int, task_description: str) -> None:
    """Start a new transcription task for a file.

    Args:
        file_uuid: UUID of the media file
        file_id: ID of the media file (for logging)
        task_description: Description of the task type (e.g., "pending", "failed", "orphaned")
    """
    if not env_bool("SKIP_CELERY"):
        from app.services.transcription.pipeline_dispatch import dispatch_transcription_pipeline

        task_id = dispatch_transcription_pipeline(file_uuid=file_uuid, reuse_requested_options=True)
        logger.info(f"Started recovery task {task_id} for {task_description} file {file_id}")


def _recover_pending_file(db: Session, media_file: MediaFile) -> bool:
    """Recover a file stuck in pending status.

    Args:
        db: Database session
        media_file: The media file to recover

    Returns:
        True if recovery was successful
    """
    logger.info(f"File {media_file.id} stuck in pending, restarting processing")
    _start_transcription_task(str(media_file.uuid), int(media_file.id), "pending")
    return True


def _recover_failed_file(db: Session, media_file: MediaFile) -> bool:
    """Recover a file in error status that can be retried.

    Args:
        db: Database session
        media_file: The media file to recover

    Returns:
        True if recovery was successful, False otherwise
    """
    logger.info(
        f"File {media_file.id} failed, attempting retry (attempt {int(media_file.retry_count or 0) + 1})"
    )

    success = reset_file_for_retry(db, int(media_file.id), reset_retry_count=False)
    if success:
        _start_transcription_task(str(media_file.uuid), int(media_file.id), "failed")
        return True
    return False


def _recover_orphaned_file(db: Session, media_file: MediaFile) -> bool:
    """Recover an orphaned file.

    Args:
        db: Database session
        media_file: The media file to recover

    Returns:
        True if recovery was successful
    """
    logger.info(f"File {media_file.id} orphaned, attempting recovery restart")

    # Reset status to pending and try again
    set_media_file_status(media_file, FileStatus.PENDING)
    media_file.active_task_id = None
    media_file.task_started_at = None
    db.commit()

    _start_transcription_task(str(media_file.uuid), int(media_file.id), "orphaned")
    return True


def _update_recovery_tracking(db: Session, media_file: MediaFile) -> None:
    """Update recovery tracking fields for a file.

    Args:
        db: Database session
        media_file: The media file to update
    """
    # `recovery_attempts` is a nullable Integer whose 0 is a PYTHON-side default, so any
    # row written by raw SQL, a migration backfill or an explicit UPDATE holds NULL and a
    # bare `+= 1` is a TypeError. Normalize on read the way every other counter read here does.
    media_file.recovery_attempts = int(media_file.recovery_attempts or 0) + 1
    media_file.last_recovery_attempt = datetime.now(UTC)
    media_file.active_task_id = None
    media_file.task_started_at = None
    db.commit()


def recover_stuck_file(db: Session, file_id: int) -> bool:
    """Attempt to recover a stuck file.

    Args:
        db: Database session
        file_id: ID of the stuck file

    Returns:
        True if recovery was successful, False otherwise

    Raises:
        FileUnderTakedownError: The file is quarantined; nothing was changed.
    """
    media_file = get_refreshed_object(db, MediaFile, file_id)
    if not media_file:
        return False
    if is_under_takedown(media_file):
        # Re-read here because the scan and this call are separate reads; a takedown in between
        # must not dispatch the file or reset it (the ERROR branch deletes the transcript, the
        # takedown's evidence). The sweeps pick it up again after release (D-046).
        logger.warning(f"Not recovering file {file_id}: it is under takedown")
        raise FileUnderTakedownError()

    try:
        # Cancel any active task
        if media_file.active_task_id:
            cancel_active_task(db, file_id)

        # Handle different file statuses
        if media_file.status == FileStatus.PENDING:
            return _recover_pending_file(db, media_file)

        if media_file.status == FileStatus.ERROR and system_settings_service.should_retry_file(
            db, int(media_file.retry_count or 0)
        ):
            return _recover_failed_file(db, media_file)

        if media_file.status == FileStatus.ORPHANED:
            return _recover_orphaned_file(db, media_file)

        # Handle files with transcript data. Routed through the same takedown-aware
        # helpers as the two pipeline writers above for consistency -- not reachable
        # for a quarantined row today (this branch only runs for a PROCESSING file
        # with no live task), but a direct `media_file.status =` here would be the
        # same footgun issue #824 was about if that ever changes.
        if media_file.transcript_segments:
            from app.services.takedown.takedown_service import apply_processing_status
            from app.services.takedown.takedown_service import stamp_completion_time

            apply_processing_status(media_file, FileStatus.COMPLETED)
            stamp_completion_time(media_file, datetime.now(UTC))
        else:
            # No transcript data, mark as orphaned for potential retry
            set_media_file_status(media_file, FileStatus.ORPHANED)
            media_file.force_delete_eligible = True

        # Update recovery tracking
        _update_recovery_tracking(db, media_file)
        logger.info(f"Recovered stuck file {file_id}, new status: {media_file.status}")
        return True

    except Exception as e:
        logger.error(f"Failed to recover stuck file {file_id}: {e}", exc_info=True)
        # Recovery branches above COMMIT before dispatching, so landing here means
        # the file was already changed and the restart never happened. Record the
        # ATTEMPT so a repeatedly-failing file shows up in recovery_attempts instead
        # of looking untried. Status/last_error_message are written by
        # dispatch_transcription_pipeline itself when dispatch was the failure (#906).
        with contextlib.suppress(Exception):
            db.rollback()
            failed_file = get_refreshed_object(db, MediaFile, file_id)
            if failed_file is not None:
                _update_recovery_tracking(db, failed_file)
        return False
