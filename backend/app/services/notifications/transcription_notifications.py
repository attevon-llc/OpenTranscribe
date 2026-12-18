"""Progress notifications published while a file is transcribed."""

import logging

from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.core.enums import TranscriptionStage
from app.db.session_utils import session_or_own
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.services.files.file_progress import clear_frame
from app.services.files.file_progress import store_frame
from app.services.notifications.file_ws_event import send_ws_event_for_file

logger = logging.getLogger(__name__)

#: What a best-effort notification can hit: the DB read, the Redis pub/sub, a socket.
_NOTIFY_ERRORS = (SQLAlchemyError, RedisError, OSError)


def _invalidate_user_files(user_id: int) -> None:
    """Tell the gallery/status page to re-fetch this user's files.

    Called on both a successful AND a quarantine-suppressed send: the
    notification itself is withheld when suppressed, but the SPA's cached
    file list may still show a file that was just taken down — invalidating
    lets the next fetch correctly drop it. Skipping this on the suppressed
    path would leave a stale cached view of a now-hidden file.
    """
    try:
        from app.services.system.redis_cache_service import redis_cache

        redis_cache.invalidate_user_files(user_id)
    except _NOTIFY_ERRORS:
        logger.debug("Cache invalidation after status change failed", exc_info=True)


def get_file_metadata(file_id: int, db: Session | None = None) -> dict:
    """Get basic file metadata for notifications (on ``db`` when the caller is a request)."""
    try:
        with session_or_own(db) as session:
            media_file = session.query(MediaFile).filter(MediaFile.id == file_id).first()
            if media_file:
                return {
                    "file_uuid": str(media_file.uuid),  # Include UUID
                    "filename": media_file.filename,
                    "content_type": media_file.content_type,
                    "file_size": media_file.file_size,
                }
    except SQLAlchemyError:
        if db is not None:
            db.rollback()  # the request goes on using this session
        logger.warning("Failed to get file metadata for file %s", file_id, exc_info=True)

    # Return minimal data if query fails
    return {
        "file_uuid": None,  # Unknown UUID
        "filename": f"File {file_id}",
        "content_type": "unknown",
        "file_size": 0,
    }


def send_notification_via_redis(
    user_id: int,
    file_id: int,
    status: FileStatus,
    message: str,
    progress: int = 0,
    duration_seconds: float | None = None,
    stage: TranscriptionStage | None = None,
) -> bool:
    """Send notification via Redis pub/sub from synchronous context (like Celery worker).

    Args:
        user_id: User ID
        file_id: File ID
        status: File status
        message: Status message
        progress: Progress percentage
        stage: The transcription sub-stage this frame belongs to, sent as ``stage``.
            Omitted from the payload when ``None`` (terminal frames); the client then
            keeps the stage it last saw.
        duration_seconds: How long the task actually ran (issue #753's duration
            chip) — the caller's job to compute (see
            ``services.jobs.task_status.update_task_status``), never derived from
            ``MediaFile.duration`` (the recording's length, not processing
            time). Omitted from the payload entirely when unknown, rather
            than sent as 0 or null, so the frontend can tell "no data" apart
            from "took no time".

    Returns:
        True if notification was sent successfully, False otherwise
    """
    try:
        # Checked BEFORE the metadata load below, so a quarantined file's
        # filename is never even read off the DB for this purpose (issue #908).
        from app.services.files.file_availability import is_notification_suppressed

        if is_notification_suppressed(file_id, user_id):
            # The notification itself is withheld, but the gallery/status page
            # must still learn the file's visibility changed — see
            # _invalidate_user_files' docstring for why this stays on the
            # suppressed path.
            _invalidate_user_files(user_id)
            return False

        # Get file metadata
        file_metadata = get_file_metadata(file_id)

        # Prepare notification data
        data = {
            "file_id": file_metadata.get("file_uuid"),  # Use UUID from metadata
            "status": status.value,
            "message": message,
            "progress": progress,
            "filename": file_metadata["filename"],
            "content_type": file_metadata["content_type"],
            "file_size": file_metadata["file_size"],
        }
        if duration_seconds is not None:
            data["duration_seconds"] = duration_seconds
        if stage is not None:
            data["stage"] = TranscriptionStage(stage).value

        result = send_ws_event_for_file(user_id, "transcription_status", data, file_id=file_id)

        # Invalidate caches so gallery / status page reflect the new state
        _invalidate_user_files(user_id)

        return result

    except _NOTIFY_ERRORS:
        logger.error("Failed to send notification via Redis for file %s", file_id, exc_info=True)
        return False


def send_notification_with_retry(
    user_id: int,
    file_id: int,
    status: FileStatus,
    message: str,
    progress: int = 0,
    max_retries: int = 3,
    duration_seconds: float | None = None,
    stage: TranscriptionStage | None = None,
) -> bool:
    """Send notification with retry logic.

    Args:
        user_id: User ID
        file_id: File ID
        status: File status
        message: Status message
        progress: Progress percentage
        max_retries: Maximum number of retry attempts
        duration_seconds: See ``send_notification_via_redis``.
        stage: See ``send_notification_via_redis``.

    Returns:
        True if notification was eventually sent, False if all retries failed
    """
    for retry in range(max_retries):
        try:
            success = send_notification_via_redis(
                user_id,
                file_id,
                status,
                message,
                progress,
                duration_seconds=duration_seconds,
                stage=stage,
            )
            if success:
                logger.info(
                    f"Successfully sent notification for file {file_id} on attempt {retry + 1}"
                )
                return True

            # A `False` from send_notification_via_redis is either a genuine
            # transient failure (worth retrying) or a quarantine suppression
            # (issue #908) — retrying the latter for 3 attempts with a sleep
            # between each, then logging an "after 3 attempts" error, fired on
            # every progress tick of every quarantined file for no reason: the
            # send was never going to succeed, because it was never meant to.
            from app.services.files.file_availability import is_notification_suppressed

            if is_notification_suppressed(file_id, user_id):
                logger.debug(
                    f"Notification for file {file_id} is quarantine-suppressed; not retrying"
                )
                return False

            logger.warning(f"Failed to send notification (attempt {retry + 1}/{max_retries})")
        except _NOTIFY_ERRORS:
            logger.warning(
                "Failed to send notification (attempt %d/%d)",
                retry + 1,
                max_retries,
                exc_info=True,
            )

        if retry < max_retries - 1:  # Don't sleep on the last attempt
            import time

            time.sleep(0.2)  # Short delay before retry

    logger.error(f"Failed to send notification for file {file_id} after {max_retries} attempts")
    return False


def send_progress_notification(
    user_id: int,
    file_id: int,
    progress: float,
    message: str,
    stage: TranscriptionStage | None = None,
) -> None:
    """Send a ``transcription_status`` processing frame.

    Args:
        user_id: Recipient.
        file_id: The file being processed.
        progress: 0.0-1.0, sent as a whole percent.
        message: English step text.
        stage: The sub-stage the client files this frame under. Every call site in
            ``app/`` passes one (``tests/unit/test_transcription_stage_wire.py`` fails on a
            new site without it); optional only so an older caller keeps working, in which
            case the client keeps its current stage.
    """
    progress_percent = int(progress * 100)
    store_frame(file_id, progress_percent, message, stage.value if stage else None)
    send_notification_with_retry(
        user_id, file_id, FileStatus.PROCESSING, message, progress=progress_percent, stage=stage
    )


def send_transcript_ready_notification(user_id: int, file_id: int) -> None:
    """Tell the client the transcript is durable and readable, ahead of completion.

    Segments are committed and the read endpoints ungated well before the job finishes —
    speaker matching, indexing and enrichment all still follow. Announcing it here lets the
    reader open the transcript at that moment rather than waiting out the rest, with speaker
    labels attaching in place afterwards through the existing ``speaker_updated`` events.

    Deliberately its own event type: ``transcription_status`` carries the job lifecycle, and a
    client treating this as "finished" would stop the progress UI early. Best effort — a
    transcript that fails to announce itself is still shown at completion.
    """
    try:
        from app.utils import benchmark_timing

        if benchmark_timing.benchmark_enabled():
            with session_scope() as db:
                mf = db.query(MediaFile).filter(MediaFile.id == file_id).first()
                active_task_id = str(mf.active_task_id) if mf and mf.active_task_id else None
            benchmark_timing.mark(active_task_id, "transcript_ready")
    except _NOTIFY_ERRORS:
        logger.debug("transcript_ready mark failed for file %s", file_id, exc_info=True)

    try:
        # Checked before the metadata load, same as send_notification_via_redis —
        # a quarantined file's filename is never read off the DB for this purpose.
        from app.services.files.file_availability import is_notification_suppressed

        if is_notification_suppressed(file_id, user_id):
            logger.debug(f"transcript_ready notification suppressed for file {file_id}")
            return

        file_metadata = get_file_metadata(file_id)
        send_ws_event_for_file(
            user_id,
            "transcript_ready",
            {
                "file_id": file_metadata.get("file_uuid"),
                "filename": file_metadata["filename"],
            },
            file_id=file_id,
        )
    except _NOTIFY_ERRORS:
        logger.debug("transcript_ready notification failed for file %s", file_id, exc_info=True)


def send_completion_notification(
    user_id: int, file_id: int, duration_seconds: float | None = None
) -> None:
    """Send transcription completed notification.

    Marks ``completion_notified`` in the benchmark hash immediately before
    the WebSocket event fires so the user-perceived "done" timestamp is
    captured accurately. We resolve the active task_id from the MediaFile
    row rather than threading it through every caller — that's the single
    source of truth for the task currently driving this file.

    ``duration_seconds`` (issue #753) must come from the caller —
    ``services.jobs.task_status.update_task_status``'s return value — because by the time
    this function runs, ``update_task_status`` has already cleared
    ``MediaFile.task_started_at``, which is the only record of when the
    just-finished task began.
    """
    clear_frame(file_id)
    # Best-effort benchmark marker (no-op when ENABLE_BENCHMARK_TIMING=false).
    try:
        from app.utils import benchmark_timing

        if benchmark_timing.benchmark_enabled():
            with session_scope() as db:
                mf = db.query(MediaFile).filter(MediaFile.id == file_id).first()
                active_task_id = str(mf.active_task_id) if mf and mf.active_task_id else None
            benchmark_timing.mark(active_task_id, "completion_notified")
    except _NOTIFY_ERRORS:
        logger.debug("completion_notified mark failed for file %s", file_id, exc_info=True)

    send_notification_with_retry(
        user_id,
        file_id,
        FileStatus.COMPLETED,
        "Transcription completed successfully",
        progress=100,
        duration_seconds=duration_seconds,
    )

    # Also send a file_updated notification to refresh the gallery item
    try:
        # Hoisted above the file_data assembly (issue #908): a quarantined
        # file's title/author/thumbnail must never be read off the DB for
        # this purpose, matching the other two notifications in this module.
        from app.services.files.file_availability import is_notification_suppressed

        if is_notification_suppressed(file_id, user_id):
            logger.debug(f"file_updated notification suppressed for file {file_id}")
            return

        # Get updated file data for gallery
        with session_scope() as db:
            media_file = db.query(MediaFile).filter(MediaFile.id == file_id).first()
            if media_file:
                # Import formatting service to include display_status
                from app.services.files.formatting_service import FormattingService

                # Create file data for gallery update with all formatted fields
                file_data = {
                    "id": str(media_file.uuid),  # Use UUID for frontend
                    "filename": media_file.filename,
                    "status": media_file.status.value if media_file.status else "completed",
                    "content_type": media_file.content_type,
                    "file_size": media_file.file_size,
                    "title": media_file.title,
                    "author": media_file.author,
                    "duration": media_file.duration,
                    "thumbnail_url": f"/api/files/{media_file.uuid}/thumbnail"  # Use UUID in URL
                    if media_file.thumbnail_path
                    else None,
                    "upload_time": media_file.upload_time.isoformat()
                    if media_file.upload_time
                    else None,
                    # ASR provider metadata — allows the frontend to display
                    # "Transcribed by Deepgram Nova-3" without a follow-up API call.
                    "asr_provider": media_file.asr_provider,
                    "asr_model": media_file.asr_model,
                    # Add formatted fields that the frontend expects
                    "formatted_duration": FormattingService.format_duration(media_file.duration),
                    "formatted_upload_date": FormattingService.format_upload_date(
                        media_file.upload_time
                    ),
                    "formatted_file_age": FormattingService.format_file_age(media_file.upload_time),
                    "formatted_file_size": FormattingService.format_bytes_detailed(
                        media_file.file_size
                    ),
                    "display_status": FormattingService.format_status(media_file.status),
                    "status_badge_class": FormattingService.get_status_badge_class(
                        media_file.status.value
                    ),
                }

                # Send file_updated notification
                send_ws_event_for_file(
                    user_id,
                    "file_updated",
                    {
                        "file_id": str(media_file.uuid),  # Use UUID
                        "file": file_data,
                        "status": "completed",
                        "message": "File processing completed",
                    },
                    file_id=file_id,
                )
                logger.info(f"Sent file_updated notification for completed file {file_id}")

    except _NOTIFY_ERRORS:
        logger.error("Failed to send file_updated notification for file %s", file_id, exc_info=True)


def send_error_notification(user_id: int, file_id: int, error_message: str) -> None:
    """Send transcription error notification.

    Routes the message through `ErrorCategorizationService` so the notification carries a
    fixed, user-facing sentence rather than raw exception text (issue #786). The pipeline
    failure handlers already pass the fixed sentence they stored (#959) and log the raw
    exception themselves; a raw message passed here is logged at ERROR with the file id.
    """
    clear_frame(file_id)
    from app.services.transcription.error_categorization_service import ErrorCategorizationService

    logger.error(f"Transcription failed for file {file_id}: {error_message}")
    info = ErrorCategorizationService.get_error_info(error_message)
    send_notification_with_retry(
        user_id,
        file_id,
        FileStatus.ERROR,
        info["user_message"],
        progress=0,
    )
