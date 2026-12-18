"""Celery tasks for speaker clustering and audio clip extraction."""

import contextlib
import logging
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from app.core.celery import celery_app
from app.core.constants.notifications import NOTIFICATION_TYPE_CLUSTERING_COMPLETE
from app.core.constants.notifications import NOTIFICATION_TYPE_CLUSTERING_FILE_COMPLETE
from app.core.constants.notifications import NOTIFICATION_TYPE_CLUSTERING_PROGRESS
from app.core.enums import PostProcessingTask
from app.core.queues import CPUPriority
from app.core.queues import GPUPriority
from app.core.task_policy import DurableTask
from app.db.session_utils import session_scope
from app.services.files.post_processing_status import tracks_post_processing
from app.services.notifications.file_ws_event import send_ws_event_for_file
from app.services.privacy.policy import voiceprints_allowed_for_file
from app.services.voiceprint_upgrade.control import upgrade_in_progress
from app.utils.websocket_notify import send_ws_event

logger = logging.getLogger(__name__)


def _send_clustering_progress(
    user_id: int,
    step: int,
    total_steps: int,
    message: str,
    progress: float,
    running: bool = True,
    eta_seconds: float | None = None,
) -> None:
    """Send clustering progress via WebSocket notification."""
    data: dict = {
        "step": step,
        "total_steps": total_steps,
        "message": message,
        "progress": progress,
        "running": running,
    }
    if eta_seconds is not None:
        data["eta_seconds"] = eta_seconds
    send_ws_event(user_id, NOTIFICATION_TYPE_CLUSTERING_PROGRESS, data)


def _send_clustering_complete(user_id: int, result: dict) -> None:
    """Send clustering complete notification via WebSocket."""
    send_ws_event(user_id, NOTIFICATION_TYPE_CLUSTERING_COMPLETE, result)


def _send_clustering_file_complete(user_id: int, file_uuid: str, clusters_assigned: int) -> None:
    """Send per-file clustering complete notification via WebSocket."""
    send_ws_event_for_file(
        user_id,
        NOTIFICATION_TYPE_CLUSTERING_FILE_COMPLETE,
        {
            "file_uuid": file_uuid,
            "clusters_assigned": clusters_assigned,
        },
        file_uuid=file_uuid,
    )


# What a user is told when clustering fails; the exception text goes to the log only.
_CLUSTERING_FAILED = "Speaker clustering failed"


def _send_clustering_error(user_id: int, error_message: str) -> None:
    """Send clustering error notification via WebSocket."""
    send_ws_event(
        user_id,
        NOTIFICATION_TYPE_CLUSTERING_COMPLETE,
        {
            "status": "error",
            "error": error_message,
            "running": False,
        },
    )


@celery_app.task(
    name="speaker.cluster_for_file",
    base=DurableTask,
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    priority=CPUPriority.PIPELINE_CRITICAL,
)
@tracks_post_processing(PostProcessingTask.SPEAKER_CLUSTERING, file_param="file_uuid")
def cluster_speakers_for_file(self: Any, file_uuid: str, user_id: int) -> dict[str, Any]:
    """Cluster speakers in a media file after transcription.

    Called as part of the post-transcription pipeline.

    Args:
        self: The bound Celery task instance.
        file_uuid: UUID of the media file.
        user_id: Owner user ID.
    """
    task_id = self.request.id

    with session_scope() as db:
        try:
            from app.services.clustering.speaker_clustering_service import SpeakerClusteringService
            from app.services.files.file_route_queries import get_file_by_public_uuid
            from app.services.jobs.task_status import create_task_record
            from app.services.jobs.task_status import update_task_status

            media_file = get_file_by_public_uuid(db, file_uuid)
            if not media_file:
                logger.warning(f"Media file {file_uuid} not found for clustering")
                return {"status": "skipped", "reason": "file_not_found"}

            # Privacy policy (#1280), asked fresh at run time: a file queued before its owner
            # or organization switched voiceprints off must not have a centroid stored.
            if not voiceprints_allowed_for_file(db, int(media_file.id)):
                logger.info(f"Clustering for file {file_uuid} skipped by privacy policy")
                return {"status": "skipped", "reason": "skipped_by_policy"}

            # Tracked via active_task_id so the delete, cancel and reprocess paths that read
            # it can see this task is live and refuse a concurrent delete — clustering
            # writes to the same speaker-embedding OpenSearch plane a file delete
            # cleans up, so an unguarded delete mid-cluster can leave orphaned
            # embeddings the same way an untracked search_indexing run left orphaned
            # transcript chunks.
            create_task_record(db, task_id, user_id, int(media_file.id), "speaker_clustering")
            update_task_status(db, task_id, "in_progress", progress=0.1)

            service = SpeakerClusteringService(db)
            clusters = service.cluster_speakers_for_file(int(media_file.id), user_id)

            result = {
                "status": "completed",
                "file_uuid": file_uuid,
                "clusters_assigned": len(clusters),
            }
            logger.info(
                f"Clustered speakers for file {file_uuid}: {len(clusters)} cluster assignments"
            )

            update_task_status(db, task_id, "completed", progress=1.0, completed=True)

            _send_clustering_file_complete(user_id, file_uuid, len(clusters))

            return result

        except Exception as e:
            logger.exception(f"Error clustering speakers for file {file_uuid}")
            try:
                from app.services.jobs.task_status import update_task_status

                update_task_status(db, task_id, "failed", error_message=str(e), completed=True)
            except SQLAlchemyError:
                logger.exception("Could not record clustering failure status")
            raise self.retry(exc=e) from e


@celery_app.task(
    name="speaker.recluster_all",
    base=DurableTask,
    bind=True,
    max_retries=1,
    default_retry_delay=60,
    priority=GPUPriority.USER_RECLUSTER,
)
def recluster_all_speakers(
    self: Any, user_id: int, threshold: float | None = None
) -> dict[str, Any]:
    """Full re-clustering of all speakers for a user.

    Triggered manually from the UI. Uses a per-user Redis lock to prevent
    concurrent re-clustering runs.

    Args:
        self: The bound Celery task instance.
        user_id: Owner user ID.
        threshold: Optional clustering threshold override.
    """
    from app.utils.task_lock import task_lock_manager

    with session_scope() as db:
        upgrading = upgrade_in_progress(db)
    if upgrading:
        # Queued before the run opened: re-clustering a half-filled speakers_v5 would dissolve
        # every cluster whose members are not migrated yet.
        logger.info("Re-cluster for user %d skipped: the voiceprint upgrade is running", user_id)
        return {"status": "skipped", "reason": "voiceprint_upgrade_running"}

    lock_key = f"recluster_speakers_user_{user_id}"

    with task_lock_manager.acquire_lock(lock_key, timeout=600) as acquired:
        if not acquired:
            logger.info("Recluster lock held for user %d — retrying in 60s", user_id)
            raise self.retry(countdown=60, max_retries=30)

        with session_scope() as db:
            try:
                from app.services.clustering.speaker_clustering_service import (
                    SpeakerClusteringService,
                )

                service = SpeakerClusteringService(db)

                # Initialize progress tracker for ETA
                from app.services.jobs.progress_tracker import ProgressTracker

                clustering_tracker = ProgressTracker(
                    task_type="clustering", user_id=user_id, total=1
                )
                clustering_tracker.start(message="Starting speaker clustering...")

                def progress_cb(step: int, total: int, message: str, progress: float) -> None:
                    # Update tracker total on first call (maps step/total_steps)
                    if clustering_tracker.total != total:
                        clustering_tracker.total = total
                    state = clustering_tracker.update(step, message=message)
                    eta_seconds = state.eta_seconds if state else None
                    _send_clustering_progress(
                        user_id, step, total, message, progress, eta_seconds=eta_seconds
                    )

                kwargs: dict = {"progress_callback": progress_cb}
                if threshold is not None:
                    kwargs["threshold"] = threshold

                result = service.batch_recluster(user_id, **kwargs)

                clustering_tracker.complete(message="Clustering complete")

                logger.info(
                    "Re-clustering complete for user %d: status=%s, "
                    "clusters_created=%s, speakers_assigned=%s, singletons=%s",
                    user_id,
                    result.get("status"),
                    result.get("clusters_created"),
                    result.get("speakers_assigned"),
                    result.get("singletons"),
                )

                _send_clustering_complete(user_id, result)

                return result

            except Exception as e:
                logger.error(f"Error re-clustering speakers for user {user_id}: {e}")
                with contextlib.suppress(Exception):
                    clustering_tracker.fail(message=_CLUSTERING_FAILED)
                if self.request.retries >= self.max_retries:
                    _send_clustering_error(user_id, _CLUSTERING_FAILED)
                    raise
                raise self.retry(exc=e) from e
