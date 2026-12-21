"""Media URL processing task for background video downloading and processing.

This module provides Celery tasks for handling media video downloads and processing
asynchronously to prevent UI blocking during video import operations. It includes
progress tracking, error handling, and automatic transcription initiation.

Supports YouTube, Vimeo, Twitter/X, TikTok, and many other platforms via yt-dlp.
"""

import logging
import time
import uuid as uuid_lib
from typing import Any
from typing import TypedDict

from celery.exceptions import Retry
from sqlalchemy.orm import Session

from app.core import task_liveness
from app.core.celery import celery_app
from app.core.config import settings
from app.core.constants.media_sources import DEFAULT_AUDIO_QUALITY
from app.core.constants.media_sources import DEFAULT_VIDEO_QUALITY
from app.core.enums import FileStatus
from app.core.queues import DownloadPriority
from app.core.task_policy import TransientTask
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.services.accounts.user_queries import get_user_by_id
from app.services.files.file_status import set_media_file_status
from app.services.files.file_status import update_media_file_status
from app.services.files.formatting_service import FormattingService
from app.services.media_sources import youtube_policy
from app.services.media_sources.download_claim_queries import start_claimed_download
from app.services.media_sources.media_download_formats import DownloadOptions
from app.services.media_sources.media_download_playlist import DOWNLOAD_TASK_ID_KEY
from app.services.media_sources.media_download_service import MediaDownloadService
from app.services.media_sources.protected_media_types import MediaCredentials
from app.services.notifications.file_ws_event import send_ws_event_for_file
from app.services.transcription.error_categorization_service import ErrorCategorizationService
from app.tasks.transcription import dispatch_transcription_pipeline
from app.utils import benchmark_timing
from app.utils.error_classification import RETRIABLE_CATEGORIES
from app.utils.error_classification import categorize_error
from app.utils.task_secret_handoff import TaskSecretUnavailableError
from app.utils.task_secret_handoff import discard_task_secret
from app.utils.task_secret_handoff import fetch_task_secret
from app.utils.task_secret_handoff import media_credentials_context

logger = logging.getLogger(__name__)


def _get_user_download_settings(db: Session, user_id: int) -> dict[str, str | bool]:
    """Look up user's saved download quality preferences from the database.

    Args:
        db: Database session.
        user_id: User ID.

    Returns:
        Dict with video_quality, audio_only, and audio_quality values.
    """
    from app.services.accounts.user_setting_queries import list_user_settings

    rows = list_user_settings(
        db,
        user_id,
        ["download_video_quality", "download_audio_only", "download_audio_quality"],
    )
    settings_map = {str(row.setting_key): str(row.setting_value) for row in rows}
    return {
        "video_quality": settings_map.get("download_video_quality", DEFAULT_VIDEO_QUALITY),
        "audio_only": settings_map.get("download_audio_only", "false").lower() == "true",
        "audio_quality": settings_map.get("download_audio_quality", DEFAULT_AUDIO_QUALITY),
    }


def _resolve_download_quality(
    db: Session,
    user_id: int,
    video_quality: str | None,
    audio_only: bool | None,
    audio_quality: str | None,
) -> tuple[str, bool, str]:
    """Resolve download quality: explicit overrides → user DB prefs → system defaults.

    Args:
        db: Database session.
        user_id: User ID.
        video_quality: Optional per-download override.
        audio_only: Optional per-download override.
        audio_quality: Optional per-download override.

    Returns:
        Tuple of (video_quality, audio_only, audio_quality) with all values resolved.
    """
    if video_quality is not None and audio_only is not None and audio_quality is not None:
        return video_quality, audio_only, audio_quality

    prefs = _get_user_download_settings(db, user_id)
    return (
        video_quality if video_quality is not None else str(prefs["video_quality"]),
        audio_only if audio_only is not None else bool(prefs["audio_only"]),
        audio_quality if audio_quality is not None else str(prefs["audio_quality"]),
    )


def send_youtube_notification_via_redis(
    user_id: int, file_id: int, status: FileStatus, message: str, progress: int = 0
) -> bool:
    """Send YouTube processing notification via WebSocket."""
    from app.services.notifications.notification_service import send_task_notification

    return send_task_notification(
        user_id,
        "youtube_processing_status",
        status=status.value,
        message=message,
        file_id=file_id,
        progress=progress,
    )


class YouTubeProcessingResult(TypedDict):
    """Result structure for YouTube processing task."""

    status: str  # "success" or "error"
    message: str
    file_id: int


def _apply_pre_download_jitter() -> None:
    """Sleep a random interval before downloading (avoids bot detection)."""
    if not settings.YOUTUBE_PRE_DOWNLOAD_JITTER_ENABLED:
        return
    import random

    jitter_seconds = random.SystemRandom().uniform(
        settings.YOUTUBE_PRE_DOWNLOAD_JITTER_MIN_SECONDS,
        settings.YOUTUBE_PRE_DOWNLOAD_JITTER_MAX_SECONDS,
    )

    logger.info(f"Applying pre-download jitter: {jitter_seconds:.1f}s")
    time.sleep(jitter_seconds)


def _apply_collections_and_tags(
    db: Session,
    file_id: int,
    user_id: int,
    collection_ids: list[str] | None,
    tag_names: list[str] | None,
) -> None:
    """Assign the downloaded file to the requested collections and tags."""
    if not (collection_ids or tag_names):
        return
    from uuid import UUID as _UUID

    from app.services.files.upload_prepare_queries import add_file_to_collections
    from app.services.files.upload_prepare_queries import add_tags_to_file

    if collection_ids:
        add_file_to_collections(db, file_id, user_id, [_UUID(c) for c in collection_ids])
    if tag_names:
        # Background task: the tag belongs to the file owner.
        add_tags_to_file(db, file_id, tag_names, user_id)
    db.commit()


def _load_media_credentials(
    ref: str, user_id: int, file_id: int, file_uuid: str
) -> tuple[dict[str, str], YouTubeProcessingResult | None]:
    """Fetch the handed-off credentials, or fail the file with a non-secret message."""
    try:
        return fetch_task_secret(ref, context=media_credentials_context(user_id, file_uuid)), None
    except TaskSecretUnavailableError as exc:
        reason = str(exc)
        with session_scope() as db:
            update_media_file_status(db, file_id, FileStatus.ERROR)
        send_youtube_notification_via_redis(
            user_id=user_id,
            file_id=file_id,
            status=FileStatus.ERROR,
            message=reason,
            progress=0,
        )
        return {}, {"status": "error", "message": reason, "file_id": file_id}


def _starts_claimed_download(db: Session, media_file: MediaFile, request: Any) -> bool:
    """False when this delivery of a claimed playlist download must stand down (issue #1159).

    A playlist claims each download under one Celery task id
    (``media_playlist_processing._claim_playlist_dispatch``), and the health check sends a
    stranded claim again under that SAME id. When the first message was only late, two
    deliveries carry the id: one conditional UPDATE lets the first start and turns the other
    away. A delivery under any other id (a single-URL import, a recovery retry) is not a claimed
    dispatch and is never turned away here, and a Celery retry of the one that started carries
    on (``request.retries``).
    """
    meta = media_file.metadata_raw or {}
    if request.retries or not request.id or meta.get(DOWNLOAD_TASK_ID_KEY) != request.id:
        return True
    started = start_claimed_download(db, media_file.id, request.id)
    db.commit()
    return started


def _gate_delivery(
    db: Session, media_file: MediaFile, request: Any
) -> YouTubeProcessingResult | None:
    """The gates that end a delivery before anything is downloaded; the result to return, or None.

    The legal processing gate (the setting may have changed since the route checked, and
    recovery re-queues this task directly), then the one-start rule of a claimed playlist
    download (``_starts_claimed_download``).
    """
    from app.legal.processing_gate import check_processing_allowed_for_file
    from app.legal.processing_gate import mark_file_refused
    from app.services.takedown.takedown_processing_hold import is_under_takedown

    file_id = int(media_file.id)
    if is_under_takedown(media_file):
        # D-046: nothing is downloaded into a file under takedown; its release starts it.
        logger.info(f"URL import of {media_file.uuid} held back: the file is under takedown")
        return {"status": "skipped", "message": "The file is under takedown", "file_id": file_id}
    refusal = check_processing_allowed_for_file(db, media_file)
    if refusal is not None:
        mark_file_refused(db, file_id, refusal)
        logger.info(f"URL import of {media_file.uuid} refused: {refusal.message}")
        return {"status": "skipped", "message": refusal.message, "file_id": file_id}
    if not _starts_claimed_download(db, media_file, request):
        logger.info(f"Playlist download {request.id} for {media_file.uuid} already started")
        return {"status": "skipped", "message": "Download already started", "file_id": file_id}
    return None


def _mark_downloaded(db: Session, file_id: int, downloaded: MediaFile) -> MediaFile:
    """Stage PENDING on the downloaded row, re-read under its lock first.

    The row was loaded before a download that can take minutes; a takedown that committed
    meanwhile must not be overwritten by the stale in-memory status (D-046), so the staged write
    sees the committed ``is_quarantined`` and records PENDING behind QUARANTINED instead.
    """
    from app.services.takedown.takedown_record_queries import lock_file_row

    locked = lock_file_row(db, file_id)
    row = locked if locked is not None else downloaded
    set_media_file_status(row, FileStatus.PENDING)
    return row


def _hand_off_download(
    db: Session, file_id: int, file_uuid: str, task_id: str
) -> YouTubeProcessingResult:
    """Start the transcription of a finished download, or hold it for a takedown (D-046).

    A file taken down while it downloaded is tagged and left PENDING for its release
    (``takedown.held_content``); otherwise the 3-stage pipeline is dispatched, threading the
    ingress ``task_id`` through so every downstream stage writes into the same
    benchmark:{task_id} Redis hash. Waveform generation fires from the preprocess stage once the
    16 kHz WAV is staged in MinIO temp (Phase 2 PR #3).
    """
    from app.services.takedown.held_content import hold_stored_content

    if hold_stored_content(db, file_id):
        return {
            "status": "skipped",
            "message": "Download complete; the file is under takedown",
            "file_id": file_id,
        }
    try:
        benchmark_timing.mark(task_id, "http_response_end")
        dispatch_transcription_pipeline(
            file_uuid=file_uuid, task_id=task_id, reuse_requested_options=True
        )
        logger.info(f"Dispatched pipeline chain for MediaFile {file_id} (task_id={task_id})")
    except Exception as e:
        # Download DID succeed, but nothing will ever transcribe this file
        # (dispatch marks it ERROR — #865/#906) — reporting "success" here
        # contradicts the row this task just wrote.
        logger.error(f"Downloaded {file_id} but could not start transcription: {e}", exc_info=True)
        return {
            "status": "error",
            "message": "Download complete, but transcription could not be started.",
            "file_id": file_id,
        }
    return {"status": "success", "message": "YouTube processing completed", "file_id": file_id}


@celery_app.task(
    name="download.media_url",
    base=TransientTask,
    bind=True,
    priority=DownloadPriority.SINGLE_URL,
    max_retries=3,
    rate_limit=settings.YOUTUBE_DOWNLOAD_RATE_LIMIT or None,
)
def process_youtube_url_task(
    self: Any,
    url: str,
    user_id: int,
    file_uuid: str,
    media_credentials_ref: str | None = None,
    collection_ids: list[str] | None = None,
    tag_names: list[str] | None = None,
    video_quality: str | None = None,
    audio_only: bool | None = None,
    audio_quality: str | None = None,
) -> YouTubeProcessingResult:
    """Background task to process YouTube URL by downloading and creating media file.

    This task handles asynchronous YouTube video processing to prevent UI blocking.
    It downloads the video, updates the media file record, and starts transcription.

    Quality settings are resolved in this order:
    1. Explicit per-download overrides (if provided by the frontend)
    2. User's saved preferences from the database
    3. System defaults (best quality)

    Args:
        self: Celery task instance (automatically passed when bind=True).
        url: YouTube URL to process.
        user_id: ID of the user who initiated the request.
        file_uuid: UUID of the MediaFile record to update.
        collection_ids: Optional collection UUIDs to add the new file to.
        tag_names: Optional tag names to apply to the new file.
        media_credentials_ref: Optional opaque reference to credentials held encrypted in
            Redis for a short time (utils/task_secret_handoff.py); never the credentials.
        video_quality: Optional video quality override (e.g., "best", "1080p", "720p").
            If None, uses user's saved preference from the database.
        audio_only: Optional override to download only audio (no video stream).
            If None, uses user's saved preference from the database.
        audio_quality: Optional audio quality override (e.g., "best", "192", "128").
            If None, uses user's saved preference from the database.

    Returns:
        Dict: Processing result containing status, message, and file_id.
              Format: {"status": "success|error", "message": str, "file_id": int}

    Raises:
        Exception: Any error during processing will be caught and returned in result dict.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    file_id = None  # Initialize to handle exceptions before file_id is assigned
    credentials: MediaCredentials | None = None
    keep_credentials = False  # True only while a retry still needs the stored credentials

    # Mint the application task_id at task ingress so every subsequent stage
    # (download, thumbnail, MinIO put, DB commit, preprocess, GPU, postprocess)
    # writes into a single benchmark:{task_id} Redis hash. Phase 2 PR #9: URL
    # ingress parity with the direct-upload path.
    task_id = str(uuid_lib.uuid4())
    benchmark_timing.mark(task_id, "http_request_received")
    benchmark_timing.set_context(
        task_id,
        {
            "http_flow": "url",
            "asr_provider": "yt-dlp",
        },
    )

    try:
        logger.info(f"Starting YouTube processing task for URL: {url}, file_uuid: {file_uuid}")

        _apply_pre_download_jitter()

        # Resolve UUID to internal integer ID in a short-lived session.
        # A separate session is used intentionally: the notification below
        # requires file_id, and the second session fetches fresh state
        # (including any changes committed by other workers in between).
        with session_scope() as db:
            media_file = get_file_by_uuid(db, file_uuid)
            file_id = int(media_file.id)
            stopped = _gate_delivery(db, media_file, self.request)
            if stopped is not None:
                return stopped

        if media_credentials_ref:
            stored, failure = _load_media_credentials(
                media_credentials_ref, user_id, file_id, file_uuid
            )
            if failure is not None:
                return failure
            credentials = MediaCredentials.from_handoff(stored)

        # Send initial processing notification (needs file_id from above)
        send_youtube_notification_via_redis(
            user_id=user_id,
            file_id=file_id,
            status=FileStatus.DOWNLOADING,
            message="Starting YouTube video download...",
            progress=10,
        )

        # Open a new session with fresh state for the main processing work. The download holds
        # a lease for as long as it runs, which is what tells the stuck-download check that it
        # is alive; a Celery retry hands it back to the queue instead of releasing it.
        with (
            task_liveness.run_heartbeat(task_liveness.download_run_id(file_uuid), chained=False),
            session_scope() as db,
        ):
            # Get the user and media file records
            user = get_user_by_id(db, user_id)
            media_file = get_refreshed_object(db, MediaFile, file_id)

            # Resolve download quality: explicit overrides → user DB prefs → defaults
            video_quality, audio_only, audio_quality = _resolve_download_quality(
                db,
                user_id,
                video_quality,
                audio_only,
                audio_quality,
            )

            if not user or not media_file:
                logger.error(f"User {user_id} or MediaFile {file_id} not found")
                send_youtube_notification_via_redis(
                    user_id=user_id,
                    file_id=file_id,
                    status=FileStatus.ERROR,
                    message="User or file record not found",
                    progress=0,
                )
                return {
                    "status": "error",
                    "message": "User or file record not found",
                    "file_id": file_id if file_id is not None else 0,
                }

            # Update database status to DOWNLOADING (was QUEUED for playlist placeholders)
            set_media_file_status(media_file, FileStatus.DOWNLOADING)
            db.commit()

            media_service = MediaDownloadService()

            # Process the YouTube URL
            try:
                # Create progress callback
                def progress_callback(progress: int, message: str) -> None:
                    send_youtube_notification_via_redis(
                        user_id=user_id,
                        file_id=file_id,
                        status=FileStatus.DOWNLOADING,
                        message=message,
                        progress=progress,
                    )

                # Process using synchronous version
                updated_media_file = media_service.process_media_url_sync(
                    url=url,
                    db=db,
                    user=user,
                    media_file=media_file,
                    progress_callback=progress_callback,
                    credentials=credentials,
                    quality=DownloadOptions(video_quality, audio_only, audio_quality),
                    benchmark_task_id=task_id,
                )

                updated_media_file = _mark_downloaded(db, file_id, updated_media_file)
                with benchmark_timing.stage(task_id, "db_commit"):
                    db.commit()

                _apply_collections_and_tags(db, file_id, user_id, collection_ids, tag_names)

                # Send completion notification
                send_youtube_notification_via_redis(
                    user_id=user_id,
                    file_id=file_id,
                    status=FileStatus.PENDING,
                    message="YouTube download complete, starting transcription...",
                    progress=100,
                )

                # Also send file_updated notification to refresh the gallery with thumbnail
                try:
                    # Get updated file data for gallery
                    updated_media_file_refreshed = get_refreshed_object(db, MediaFile, file_id)
                    if updated_media_file_refreshed:
                        # Create file data for gallery update
                        file_data = {
                            "id": str(updated_media_file_refreshed.uuid),  # Use UUID for frontend
                            "filename": str(updated_media_file_refreshed.filename),
                            "status": updated_media_file_refreshed.status.value
                            if updated_media_file_refreshed.status
                            else "pending",
                            "display_status": FormattingService.format_status(
                                updated_media_file_refreshed.status
                            )
                            if updated_media_file_refreshed.status
                            else "Pending",
                            "content_type": str(updated_media_file_refreshed.content_type),
                            "file_size": int(updated_media_file_refreshed.file_size),
                            "title": str(updated_media_file_refreshed.title)
                            if updated_media_file_refreshed.title
                            else None,
                            "author": str(updated_media_file_refreshed.author)
                            if updated_media_file_refreshed.author
                            else None,
                            "duration": float(updated_media_file_refreshed.duration)
                            if updated_media_file_refreshed.duration
                            else None,
                            "thumbnail_url": f"/api/files/{updated_media_file_refreshed.uuid}/thumbnail"  # Use UUID in URL
                            if updated_media_file_refreshed.thumbnail_path
                            else None,
                            "upload_time": updated_media_file_refreshed.upload_time.isoformat()
                            if updated_media_file_refreshed.upload_time
                            else None,
                        }

                        # Send file_updated notification
                        send_ws_event_for_file(
                            user_id,
                            "file_updated",
                            {
                                "file_id": str(updated_media_file_refreshed.uuid),  # Use UUID
                                "file": file_data,
                                "status": updated_media_file_refreshed.status.value
                                if updated_media_file_refreshed.status
                                else "pending",
                                "display_status": FormattingService.format_status(
                                    updated_media_file_refreshed.status
                                )
                                if updated_media_file_refreshed.status
                                else "Pending",
                                "message": "YouTube processing completed",
                            },
                            file_id=file_id,
                        )
                        logger.info(
                            f"Sent file_updated notification for YouTube completion: {file_id}"
                        )

                except Exception:  # best-effort: the file is already completed
                    logger.exception(
                        f"Failed to send file_updated notification for YouTube completion {file_id}"
                    )

                return _hand_off_download(db, file_id, file_uuid, task_id)

            except Exception as e:
                error_msg = str(e)
                error_category = categorize_error(error_msg)
                # The raw text stays in the logs below; users only ever see this sentence.
                user_message = ErrorCategorizationService.classify_failure(error_msg).user_message

                # Check if this is a retriable error using the canonical set
                is_retriable = error_category in RETRIABLE_CATEGORIES

                if (
                    is_retriable
                    and self.request.retries < self.max_retries
                    and youtube_policy.current_youtube_policy().auto_retry_enabled
                ):
                    # Calculate backoff: 30s, 120s, 480s
                    countdown = 30 * (2**self.request.retries)
                    logger.warning(
                        f"Download attempt {self.request.retries + 1}/{self.max_retries} "
                        f"failed for {url}: {error_msg}. "
                        f"Retrying in {countdown}s...",
                        exc_info=True,
                    )

                    # Update status to show retry is pending
                    media_file.last_error_message = (
                        f"Retry {self.request.retries + 1}/{self.max_retries}: {user_message}"
                    )
                    db.flush()

                    send_youtube_notification_via_redis(
                        user_id=user_id,
                        file_id=file_id,
                        status=FileStatus.PROCESSING,
                        message=f"Download failed, retrying in {countdown}s...",
                        progress=5,
                    )

                    # Raise to trigger Celery retry (non-blocking, frees worker)
                    raise self.retry(countdown=countdown, exc=e) from None

                # Non-retriable error or last attempt failed
                logger.error(
                    f"Download failed after {self.request.retries + 1} attempts "
                    f"for {url}: {error_msg}",
                    exc_info=True,
                )

                media_file.last_error_message = error_msg
                media_file.error_category = error_category.value
                db.flush()
                update_media_file_status(db, int(media_file.id), FileStatus.ERROR)

                # Send error notification
                send_youtube_notification_via_redis(
                    user_id=user_id,
                    file_id=file_id,
                    status=FileStatus.ERROR,
                    message=f"YouTube processing failed: {user_message}",
                    progress=0,
                )

                return {
                    "status": "error",
                    "message": user_message,
                    "file_id": file_id if file_id is not None else 0,
                }

    except Retry:
        # self.retry() above raises celery.exceptions.Retry to ask the worker
        # to reschedule this task. It is an Exception subclass, so it must be
        # re-raised here before the generic handler below — otherwise this
        # outer except swallows it, converts it into an ordinary error
        # response, and Celery's tracer never sees the retry request at all.
        keep_credentials = True
        raise
    except Exception as e:
        logger.exception("Unexpected error in YouTube processing task")
        user_message = ErrorCategorizationService.classify_failure(str(e)).user_message

        # Send error notification only if file_id was assigned
        if file_id is not None:
            send_youtube_notification_via_redis(
                user_id=user_id,
                file_id=file_id,
                status=FileStatus.ERROR,
                message=f"Unexpected error: {user_message}",
                progress=0,
            )

        return {
            "status": "error",
            "message": user_message,
            "file_id": file_id if file_id is not None else 0,
        }
    finally:
        if not keep_credentials:
            discard_task_secret(media_credentials_ref)
