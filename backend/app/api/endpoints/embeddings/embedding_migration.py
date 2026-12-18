"""
API endpoints for speaker embedding migration status (v3 to v4).

Status, progress, stop, finalize and mode. Extraction itself is not started here: the v5
voiceprint upgrade re-embeds through ``ot-engine`` (``/admin/voiceprint-upgrade``).
"""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.embeddings.migration_stop import BATCH_REVOCATION_FAILED
from app.api.endpoints.embeddings.migration_stop import clear_stop_tracker
from app.api.endpoints.embeddings.migration_stop import revoke_batch_tasks
from app.core.db_overload import reraise_db_overload
from app.core.exceptions import DomainError
from app.core.redis import get_request_redis
from app.db.base import get_db
from app.db.session_utils import end_read_transaction
from app.models.user import User
from app.services.embeddings.embedding_mode_service import EmbeddingModeService
from app.services.embeddings.migration_file_queries import completed_file_count
from app.services.embeddings.migration_file_queries import completed_file_ids
from app.services.embeddings.migration_lock_service import migration_lock
from app.services.embeddings.migration_progress_service import MigrationStatus
from app.services.embeddings.migration_progress_service import migration_progress
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.privacy.migration_scope import summarize_migration_scopes

router = APIRouter()
logger = logging.getLogger(__name__)


def _compute_ground_truth_status(db: Session) -> dict | None:
    """Compute true migration state from OpenSearch + DB when Redis data is stale.

    Only counts files that have embeddable speakers (>= 0.5s segments).
    Files with no speakers or only sub-0.5s segments are excluded — they
    legitimately cannot produce embeddings and are not "stalled".

    Returns dict with stalled info or None if not stalled. Raises when the database or
    OpenSearch cannot be read: "not stalled" is a verdict, an outage is not one.
    """
    from app.tasks.embedding_migration_v4_scope import _count_embeddable_speakers_per_file
    from app.tasks.embedding_migration_v4_scope import _get_already_migrated_file_ids

    completed_ids = completed_file_ids(db)

    if not completed_ids:
        return None

    # Only count files that actually have embeddable speakers
    embeddable_counts = _count_embeddable_speakers_per_file(completed_ids, db)
    # The OpenSearch aggregation behind the next call holds no Postgres transaction.
    end_read_transaction(db)
    migratable_ids = {fid for fid, count in embeddable_counts.items() if count > 0}

    if not migratable_ids:
        return None

    already_migrated_ids = _get_already_migrated_file_ids(db)
    migrated_count = len(migratable_ids & already_migrated_ids)

    remaining = len(migratable_ids) - migrated_count
    if remaining <= 0:
        return None

    return {
        "stalled": True,
        "total_completed_files": len(migratable_ids),
        "migrated_files": migrated_count,
        "remaining_files": remaining,
    }


@router.get("/status")
def get_migration_status(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    Get the current speaker embedding migration status.

    Returns information about:
    - Current embedding mode (v3 or v4)
    - Whether migration is needed
    - Document counts in each index
    - Progress tracking (if migration is running)
    - Stalled migration detection (when Redis data expired)
    - ``policy_skipped``: how many files and scopes a migration would skip because their
      voiceprint switch is off, so the admin is warned before starting

    Degrades gracefully when OpenSearch is unavailable: still 200, with
    ``{"status": "error", "message": "OpenSearch not available"}`` in place of
    the index fields; ``mode_info``/``progress``/``stalled`` are always present
    (mode defaults to v4, progress to the not-running envelope).
    """
    from app.tasks.embedding_migration_v4_scope import get_migration_status as read_status

    try:
        status = read_status()

        # Add mode info
        status["mode_info"] = EmbeddingModeService.get_mode_info()

        # Add progress tracking info from Redis
        progress = migration_progress.get_status()
        status["progress"] = progress

        # Issue #657, defect 4: this was hardcoded False even after the lock
        # was actually wired up - now reports the real lock state.
        status["transcription_paused"] = migration_lock.is_active()

        # Issue #657, defect 6: the UI ETA used to multiply v3_document_count
        # (speaker DOCUMENTS) by a per-file constant, as if they were files -
        # overcounting by however many speakers the average file has.
        # completed_file_count is the actual unit the ETA formula needs.
        status["completed_file_count"] = completed_file_count(db)

        # Privacy policy (#1280, plan Q3): the scopes this run will skip, shown BEFORE it starts.
        status["policy_skipped"] = summarize_migration_scopes(db).to_dict()

        # Detect stalled migration: v4 index has docs but mode is still v3
        # and Redis progress is empty/expired (no running migration)
        status["stalled"] = False
        if (
            not progress.get("running")
            and status.get("current_mode") == "v3"
            and status.get("v4_document_count", 0) > 0
        ):
            try:
                ground_truth = _compute_ground_truth_status(db)
            except (SQLAlchemyError, *CLUSTER_UNAVAILABLE_ERRORS) as exc:
                # An overload is the request's 503; any other outage is reported rather
                # than answered as "not stalled".
                reraise_db_overload(exc)
                logger.warning("Could not compute ground truth status: %s", exc, exc_info=True)
                status["stalled_check_failed"] = True
            else:
                if ground_truth:
                    status["stalled"] = True
                    status["stalled_info"] = ground_truth

        return status

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error getting migration status: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.get("/progress")
def get_migration_progress(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> MigrationStatus:
    """
    Get detailed migration progress information.

    Returns:
    - running: Whether a migration is currently in progress
    - total_files: Total number of files to process
    - processed_files: Number of files processed so far
    - failed_files: List of file UUIDs that failed
    - started_at: When the migration started
    - completed_at: When the migration completed (if finished)
    - last_updated: Last progress update timestamp
    """
    try:
        return migration_progress.get_status()
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error getting migration progress: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.post("/stop")
def stop_migration(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    Force stop a running migration.

    Note: This does not actually stop running Celery tasks - they will continue
    to completion. This endpoint marks the migration as stopped and prevents
    new tasks from being dispatched.

    For a full stop, you would need to revoke the Celery tasks manually.
    """
    try:
        if not migration_progress.is_running():
            return {
                "status": "not_running",
                "message": "No migration is currently running",
            }

        success = migration_progress.force_stop()

        # Release the migration lock (issue #657, defect 4) - a stopped
        # migration must not leave transcription backing off forever.
        migration_lock.deactivate()

        # Revoke any in-flight batch tasks
        revoked_count, revoke_failed = revoke_batch_tasks(
            get_request_redis(), "embedding_migration:batch_task_ids"
        )
        if revoked_count:
            logger.info("Revoked %d embedding migration batch tasks", revoked_count)

        # Clear ProgressTracker so queue status clears immediately
        clear_stop_tracker("migration", current_user.id)

        # Notify frontend via WebSocket
        from app.core.constants.notifications import NOTIFICATION_TYPE_MIGRATION_COMPLETE
        from app.utils.websocket_notify import send_ws_event

        # send_ws_event logs its own failures and never raises.
        send_ws_event(
            current_user.id,
            NOTIFICATION_TYPE_MIGRATION_COMPLETE,
            {"status": "stopped", "message": "Migration stopped by user"},
        )

        if success:
            logger.warning("Migration force stopped by user")
            stopped: dict[str, Any] = {
                "status": "stopped",
                "message": "Migration stopped and transcription lock released.",
            }
            if revoke_failed:
                stopped["warnings"] = [BATCH_REVOCATION_FAILED]
            return stopped
        return {
            "status": "error",
            "message": "Failed to stop migration",
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error stopping migration: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.post("/finalize")
def finalize_migration(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    Finalize the v4 migration by swapping indices.

    This should be called after all extraction tasks complete.
    It will:
    1. Backup the current v3 index
    2. Swap the v4 index to be the primary
    3. Clear the mode cache
    4. Clear migration progress tracking

    Note: Check /progress endpoint to ensure all tasks are complete before calling.
    """
    from app.tasks.embedding_migration_v4_finalize import finalize_v4_migration_task

    # Check if migration is still running
    progress = migration_progress.get_status()
    if progress.get("running"):
        processed = progress.get("processed_files", 0)
        total = progress.get("total_files", 0)
        return {
            "status": "still_running",
            "message": f"Migration still in progress ({processed}/{total} files processed). "
            "Wait for completion before finalizing.",
            "progress": progress,
        }

    try:
        task = finalize_v4_migration_task.delay(user_id=current_user.id)

        logger.info(f"Started finalization task: {task.id}")

        return {
            "status": "started",
            "task_id": task.id,
            "message": "Finalization task dispatched.",
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error starting finalization: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.delete("/progress")
def clear_progress(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    Clear the migration progress tracking from Redis.

    Use this to reset stale progress data if a migration was interrupted
    and you want to start fresh.

    Warning: Only use this if you are sure no migration is running.
    """
    try:
        if migration_progress.is_running():
            return {
                "status": "error",
                "message": "Cannot clear progress while migration is running. Use /stop first.",
            }

        success = migration_progress.clear_status()

        if success:
            return {
                "status": "cleared",
                "message": "Migration progress tracking cleared.",
            }
        return {
            "status": "error",
            "message": "Failed to clear progress. Redis may be unavailable.",
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error clearing progress: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.post("/force-complete")
def force_complete_migration(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    Force-mark the migration as complete, skipping any unprocessed files.

    Use this for genuinely unrecoverable files (e.g., missing from MinIO).
    """
    from app.core.constants.notifications import NOTIFICATION_TYPE_MIGRATION_COMPLETE
    from app.utils.websocket_notify import send_ws_event

    try:
        # Compute how many files are being skipped
        ground_truth = _compute_ground_truth_status(db)
        skipped_count = ground_truth["remaining_files"] if ground_truth else 0

        # Mark migration as complete
        migration_progress.complete_migration(success=True)

        # Release the migration lock (issue #657, defect 4). force-complete
        # only stops waiting on remaining files; without this the pause
        # point in transcription's embedding extraction would keep backing
        # off against a migration that is no longer actually running.
        migration_lock.deactivate()

        # Send completion notification
        send_ws_event(
            current_user.id,
            NOTIFICATION_TYPE_MIGRATION_COMPLETE,
            {
                "status": "force_completed",
                "skipped_files": skipped_count,
                "message": f"Migration force-completed, {skipped_count} files skipped",
            },
        )

        logger.warning(
            "Migration force-completed by %s, skipping %d files",
            current_user.email,
            skipped_count,
        )

        return {
            "status": "completed",
            "message": f"Migration marked as complete. {skipped_count} files skipped.",
            "skipped_files": skipped_count,
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error("Error force-completing migration: %s", e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


@router.get("/mode")
def get_embedding_mode(
    current_user: User = Depends(get_current_active_superuser),
    db: Session = Depends(get_db),
) -> dict[str, str | int]:
    """
    Get detailed information about the current embedding mode.
    """
    return EmbeddingModeService.get_mode_info()
