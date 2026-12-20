"""Write a media file's processing status, honouring quarantine and legal hold."""

import logging
from datetime import UTC
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.db.session_utils import get_refreshed_object
from app.models.media import MediaFile

logger = logging.getLogger(__name__)


def set_media_file_status(media_file: MediaFile, status: FileStatus) -> None:
    """Stage a pipeline status on a row the caller holds (no commit, no refresh).

    For a handler or sweep that owns the transaction and is already writing the row's other
    fields. It is :func:`update_media_file_status`'s rule without its commit: a quarantined
    file keeps showing ``QUARANTINED`` and the new status goes to ``pre_quarantine_status``
    for release to restore (issue #824). Assigning ``media_file.status`` directly skips that.
    Function-local import: see :func:`update_media_file_status`.
    """
    from app.services.takedown.takedown_service import apply_processing_status

    logger.debug(f"Media file {media_file.id} state change: {media_file.status} -> {status}")
    apply_processing_status(media_file, status)


def update_media_file_status(db: Session, file_id: int, status: FileStatus) -> MediaFile | None:
    """Update media file status."""
    media_file: MediaFile | None = get_refreshed_object(db, MediaFile, file_id)
    if not media_file:
        logger.warning(f"Media file {file_id} not found")
        return None

    # Log state transition for debugging
    logger.debug(f"Media file {file_id} state change: {media_file.status} -> {status}")

    # Issue #824: this is the SECOND writer of status/completed_at (the first is
    # transcription/storage.py's update_media_file_transcription_status) and it
    # used to write both fields unconditionally -- with no quarantine/legal-hold
    # awareness at all -- reached via a separate chain
    # (postprocess.py -> update_task_status -> update_media_file_from_task_status
    # -> here). That made the first writer's guard vacuous: it would decline to
    # write, and this function would clobber QUARANTINED with COMPLETED/PROCESSING
    # moments later on the very same request. Function-local import: see
    # storage.py's identical note on why takedown_service isn't a module-level import
    # (this module is imported at the top of most pipeline modules).
    from app.services.takedown.takedown_service import apply_processing_status
    from app.services.takedown.takedown_service import stamp_completion_time

    apply_processing_status(media_file, status)

    # Set completed_at timestamp if status is COMPLETED or ERROR
    if status in [FileStatus.COMPLETED, FileStatus.ERROR]:
        stamp_completion_time(media_file, datetime.now(UTC))

    db.commit()
    db.refresh(media_file)
    return media_file
