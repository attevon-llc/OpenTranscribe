"""Periodic stuck-file recovery and orphan cleanup (:class:`FileCleanupService`).

``run_cleanup_cycle`` (the ``cleanup.periodic`` task) finds files stuck in processing and
retries them through ``utils/stuck_file_recovery``, marking a file ``ORPHANED`` and
force-delete eligible once it has used up its recovery attempts.
``force_cleanup_orphaned_files`` (the ``cleanup.deep_cleanup`` task) then destroys the
eligible files through :func:`~app.services.file_cleanup_service.purge_media_file`, the
canonical destroy every delete path shares, so the legal-hold refusal and the erasure order
live in one place. ``get_cleanup_statistics`` reports the file health counters.
"""

import logging
import time
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

from kombu.exceptions import KombuError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session_utils import session_scope
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.services.files.file_cleanup_service import forget_engine_state
from app.services.files.file_cleanup_service import purge_media_file
from app.services.files.file_cleanup_service import scrub_chat_citations
from app.services.jobs.stuck_file_recovery import check_for_stuck_files
from app.services.jobs.stuck_file_recovery import recover_stuck_file

logger = logging.getLogger(__name__)

#: A purge never leaves engine work behind, and never loops: each step is tried this many
#: times, with these pauses between tries, then the failure is reported and the next pass
#: of ``cleanup.deep_cleanup`` (the file stays force-delete eligible) tries again.
ENGINE_STEP_ATTEMPTS = 3
ENGINE_STEP_PAUSES_S = (2.0, 5.0)

ENGINE_JOB_STAGE = "engine_job_cache"


def _pause(attempt: int) -> None:
    time.sleep(ENGINE_STEP_PAUSES_S[min(attempt, len(ENGINE_STEP_PAUSES_S) - 1)])


def _stop_active_task(db: Session, file: MediaFile) -> bool:
    """Cancel the file's abandoned task, trying up to ``ENGINE_STEP_ATTEMPTS`` times.

    A cancel that fails (Redis, broker or database down) must not be followed by the purge:
    the engine job would run on, and its scratch and results would outlive the file.

    Returns:
        True when nothing is left to cancel or the cancellation was recorded.
    """
    from app.services.jobs.task_cancel import cancel_active_task

    if not file.active_task_id:
        return True
    for attempt in range(ENGINE_STEP_ATTEMPTS):
        try:
            if cancel_active_task(db, int(file.id)):
                return True
            db.refresh(file)
            if not file.active_task_id:
                return True
        except (SQLAlchemyError, KombuError, RedisError, OSError):  # retried, then reported
            logger.warning("cleanup: cancelling the task of file %s failed", file.id, exc_info=True)
            db.rollback()
        if attempt + 1 < ENGINE_STEP_ATTEMPTS:
            _pause(attempt)
    return False


def _finish_engine_forget(file_uuid: str, residual: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Retry the engine's erase of a purged file's job state, which the purge tried once.

    The row is gone, so no later pass can find this file again: the retry has to happen now.
    Bounded by ``ENGINE_STEP_ATTEMPTS``; what still fails is returned as residual.
    """
    if not any(r.get("stage") == ENGINE_JOB_STAGE for r in residual):
        return residual
    rest = [r for r in residual if r.get("stage") != ENGINE_JOB_STAGE]
    for attempt in range(ENGINE_STEP_ATTEMPTS - 1):
        _pause(attempt)
        failed = forget_engine_state(file_uuid)
        if not failed:
            return rest
    return rest + failed


class FileCleanupService:
    """Service for automated file cleanup and recovery operations."""

    def __init__(self) -> None:
        self.stuck_threshold_hours = 2
        self.orphan_threshold_hours = 12
        self.max_recovery_attempts = 3

    def run_cleanup_cycle(self) -> dict[str, Any]:
        """
        Run a complete cleanup cycle.

        Returns:
            Dictionary with cleanup results and statistics
        """
        results: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "stuck_files_checked": 0,
            "files_recovered": 0,
            "files_marked_orphaned": 0,
            "cleanup_errors": [],
            "recommendations": [],
        }

        try:
            with session_scope() as db:
                # Step 1: Check for stuck files
                stuck_file_ids = check_for_stuck_files(db, self.stuck_threshold_hours)
                results["stuck_files_checked"] = len(stuck_file_ids)

                if stuck_file_ids:
                    logger.info(f"Found {len(stuck_file_ids)} stuck files for cleanup")

                    # Step 2: Attempt recovery
                    for file_id in stuck_file_ids:
                        try:
                            success = self._attempt_file_recovery(db, file_id)
                            if success:
                                results["files_recovered"] += 1
                            else:
                                results["files_marked_orphaned"] += 1
                        except Exception as e:  # one stuck file must not stop the cycle
                            error_msg = f"Error processing stuck file {file_id}: {e!s}"
                            logger.exception(error_msg)
                            results["cleanup_errors"].append(error_msg)

                # Step 3: Handle very old orphaned files
                old_orphaned_count = self._handle_old_orphaned_files(db)
                if old_orphaned_count > 0:
                    results["recommendations"].append(
                        f"Found {old_orphaned_count} old orphaned files that may need admin attention"
                    )

                # Step 4: Generate health recommendations
                health_recommendations = self._generate_health_recommendations(db)
                results["recommendations"].extend(health_recommendations)

        except Exception as e:  # the cycle result carries the error to the caller
            error_msg = f"Critical error in cleanup cycle: {e!s}"
            logger.exception(error_msg)
            results["cleanup_errors"].append(error_msg)

        logger.info(f"Cleanup cycle completed: {results}")
        return results

    def _attempt_file_recovery(self, db: Session, file_id: int) -> bool:
        """
        Attempt to recover a single stuck file.

        Args:
            db: Database session
            file_id: ID of the file to recover

        Returns:
            True if recovery was successful, False if marked as orphaned
        """
        media_file = db.query(MediaFile).filter(MediaFile.id == file_id).first()
        if not media_file:
            return False

        # Check if we've already tried recovery too many times
        if (media_file.recovery_attempts or 0) >= self.max_recovery_attempts:
            logger.warning(
                f"File {file_id} has exceeded max recovery attempts ({self.max_recovery_attempts})"
            )
            # Mark as permanently orphaned
            media_file.status = FileStatus.ORPHANED
            media_file.force_delete_eligible = True
            db.commit()
            return False

        # Attempt recovery
        return recover_stuck_file(db, file_id)

    def _handle_old_orphaned_files(self, db: Session) -> int:
        """
        Handle files that have been orphaned for a long time.

        Args:
            db: Database session

        Returns:
            Number of old orphaned files found
        """
        threshold_time = datetime.now(UTC) - timedelta(hours=self.orphan_threshold_hours)

        old_orphaned_files = (
            db.query(MediaFile)
            .filter(
                MediaFile.status == FileStatus.ORPHANED,
                MediaFile.last_recovery_attempt < threshold_time,
            )
            .all()
        )

        for file in old_orphaned_files:
            # Mark as eligible for force deletion
            file.force_delete_eligible = True
            logger.warning(
                f"File {file.id} has been orphaned for over {self.orphan_threshold_hours} hours"
            )

        if old_orphaned_files:
            db.commit()

        return len(old_orphaned_files)

    def _generate_health_recommendations(self, db: Session) -> list[str]:
        """
        Generate system health recommendations based on file states.

        Args:
            db: Database session

        Returns:
            List of recommendation strings
        """
        recommendations = []

        # Count files by status in a single query (replaces N separate queries)
        from sqlalchemy import func

        status_rows = (
            db.query(MediaFile.status, func.count().label("cnt")).group_by(MediaFile.status).all()
        )
        status_counts = {
            r.status.value if hasattr(r.status, "value") else r.status: r.cnt for r in status_rows
        }

        # Check for concerning patterns
        error_rate = status_counts.get("error", 0) / max(sum(status_counts.values()), 1)
        if error_rate > 0.1:  # More than 10% error rate
            recommendations.append(
                f"High error rate detected: {error_rate:.1%} of files are in error state. "
                "Consider investigating processing pipeline health."
            )

        orphaned_count = status_counts.get("orphaned", 0)
        if orphaned_count > 0:
            recommendations.append(
                f"Found {orphaned_count} orphaned file(s). "
                "Consider manual review or cleanup of these files."
            )

        processing_count = status_counts.get("processing", 0)
        if processing_count > 50:  # Arbitrary threshold
            recommendations.append(
                f"Large number of files currently processing ({processing_count}). "
                "Monitor worker capacity and queue health."
            )

        return recommendations

    def force_cleanup_orphaned_files(self, db: Session, dry_run: bool = False) -> dict[str, Any]:
        """
        Force cleanup of orphaned files (admin operation).

        Destroys each eligible file through :func:`purge_media_file`, the canonical
        destroy shared with the interactive, bulk and retention paths. It used to
        go through the API-layer ``delete_media_file``, which took a *file_uuid*
        and was handed ``str(file.id)`` — an integer — so ``UUID("123")`` raised
        for every file and the whole pass reported ``successfully_deleted: 0``
        while ``run_deep_cleanup`` logged it as a success. Nothing was ever
        deleted. That call also required a ``current_user`` for its permission
        lookup, which was faked with a transient ``User(role="admin")`` added to
        the caller's live session.

        Args:
            db: Database session
            dry_run: If True, only preview what would be cleaned up

        Returns:
            Dictionary with cleanup results
        """
        results: dict[str, Any] = {
            "dry_run": dry_run,
            "eligible_for_deletion": 0,
            "successfully_deleted": 0,
            "deletion_errors": [],
            "residual_errors": [],
            "files_processed": [],
        }

        # Find files eligible for force deletion
        eligible_files = (
            db.query(MediaFile)
            .filter(
                MediaFile.force_delete_eligible.is_(True),
                MediaFile.status.in_([FileStatus.ORPHANED, FileStatus.ERROR]),
            )
            .all()
        )

        results["eligible_for_deletion"] = len(eligible_files)

        if not dry_run:
            destroyed: list[str] = []
            try:
                for file in eligible_files:
                    try:
                        # These files are orphaned/errored, but an abandoned task row can
                        # still be attached; the interactive force-delete cancels it too.
                        if not _stop_active_task(db, file):
                            raise RuntimeError("the file's task could not be cancelled")

                        file_uuid = str(file.uuid)
                        result = purge_media_file(db, file, defer_citation_scrub=destroyed)
                        if not result["deleted"]:
                            raise RuntimeError(result.get("error") or "purge_media_file failed")
                        residual = _finish_engine_forget(file_uuid, result["residual_errors"])
                        if residual:
                            results["residual_errors"].extend(residual)
                        results["successfully_deleted"] += 1
                        results["files_processed"].append(
                            {"id": int(file.id), "filename": file.filename, "status": "deleted"}
                        )
                    except Exception as e:  # recorded per file; one failure never stops the pass
                        error_msg = f"Failed to delete file {file.id}: {e!s}"
                        logger.exception(error_msg)
                        results["deletion_errors"].append(error_msg)
                        results["files_processed"].append(
                            {
                                "id": int(file.id),
                                "filename": file.filename,
                                "status": "error",
                                "error": str(e),
                            }
                        )
            finally:
                # One chat_message scan for the whole pass, not per file (issue #1337).
                if destroyed:
                    scrub_chat_citations(db, destroyed)
                    db.commit()
        else:
            # Dry run - just record what would be deleted
            for file in eligible_files:
                results["files_processed"].append(
                    {
                        "id": int(file.id),
                        "filename": file.filename,
                        "status": "would_delete",
                        "current_status": file.status,
                    }
                )

        return results

    def get_cleanup_statistics(self, db: Session) -> dict[str, Any]:
        """
        Get current cleanup statistics and system health metrics.

        Args:
            db: Database session

        Returns:
            Dictionary with statistics
        """
        stats: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "file_counts_by_status": {},
            "stuck_files_detected": 0,
            "files_eligible_for_cleanup": 0,
            "avg_processing_time_hours": 0,
            "health_score": "unknown",
        }

        # Count files by status in a single query (replaces N separate queries)
        from sqlalchemy import extract
        from sqlalchemy import func

        status_rows = (
            db.query(MediaFile.status, func.count().label("cnt")).group_by(MediaFile.status).all()
        )
        for r in status_rows:
            key = r.status.value if hasattr(r.status, "value") else r.status
            stats["file_counts_by_status"][key] = r.cnt

        # Count stuck files
        stuck_files = check_for_stuck_files(db, self.stuck_threshold_hours)
        stats["stuck_files_detected"] = len(stuck_files)

        # Count files eligible for cleanup
        eligible_count = (
            db.query(MediaFile).filter(MediaFile.force_delete_eligible.is_(True)).count()
        )
        stats["files_eligible_for_cleanup"] = eligible_count

        # Calculate average processing time via SQL aggregation (avoids full ORM hydration)
        avg_row = (
            db.query(
                func.avg(
                    extract("epoch", MediaFile.completed_at - MediaFile.task_started_at) / 3600.0
                ).label("avg_hours")
            )
            .filter(
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.task_started_at.isnot(None),
                MediaFile.completed_at.isnot(None),
            )
            .one()
        )
        if avg_row.avg_hours is not None:
            stats["avg_processing_time_hours"] = float(avg_row.avg_hours)

        # Calculate health score
        total_files = sum(stats["file_counts_by_status"].values())
        if total_files > 0:
            error_rate = stats["file_counts_by_status"].get("error", 0) / total_files
            orphaned_rate = stats["file_counts_by_status"].get("orphaned", 0) / total_files

            if error_rate < 0.05 and orphaned_rate < 0.02:
                stats["health_score"] = "healthy"
            elif error_rate < 0.1 and orphaned_rate < 0.05:
                stats["health_score"] = "fair"
            else:
                stats["health_score"] = "poor"
        else:
            stats["health_score"] = "empty"

        return stats


# Global service instance
cleanup_service = FileCleanupService()
