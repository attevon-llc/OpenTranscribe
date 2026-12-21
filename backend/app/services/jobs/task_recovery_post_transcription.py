"""Post-transcription recovery (mixin of ``TaskRecoveryService``).

Split out of ``task_recovery_service``.
"""

import logging
from datetime import UTC
from datetime import datetime

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.services.jobs.file_job_queries as file_job_queries
from app.core.task_config import RECOVERY_ATTEMPT_MARKER
from app.core.task_config import TaskRecoveryConfig
from app.models.task import Task
from app.services.jobs.task_recovery_stuck import _recovery_attempts
from app.services.jobs.task_row_supersede_queries import reopen_pending_if_slot_free
from app.services.jobs.task_status import settle_task_row
from app.utils.task_utils import TASK_STATUS_FAILED

logger = logging.getLogger(__name__)


class TaskRecoveryPostTranscriptionMixin:
    """Recovery of COMPLETED files missing post-transcription results, and of LLM tasks."""

    config: TaskRecoveryConfig

    def recover_incomplete_post_transcription_files(
        self,
        db: Session,
        incomplete_files: list,
    ) -> dict[str, int]:
        """Dispatch missing post-transcription tasks for COMPLETED files.

        For each file, dispatches whichever tasks are missing (analytics,
        speaker ID, summary, topics). Each dispatch is individually
        try/excepted so one failure doesn't block others.

        Args:
            db: Database session
            incomplete_files: List of IncompletePostTranscriptionFile from detection

        Returns:
            Dict with dispatch statistics
        """
        stats = {
            "files_processed": 0,
            "summaries_dispatched": 0,
            "topics_dispatched": 0,
            "speaker_id_dispatched": 0,
            "analytics_dispatched": 0,
            "search_indexing_dispatched": 0,
            "total_tasks_dispatched": 0,
            "dispatch_errors": 0,
        }

        summary_files = file_job_queries.media_files_by_id(
            db, [i.media_file_id for i in incomplete_files if i.missing_summary]
        )
        for incomplete in incomplete_files:
            stats["files_processed"] += 1
            file_uuid = incomplete.file_uuid

            # 1. Analytics (no LLM needed)
            if incomplete.missing_analytics:
                try:
                    from app.tasks.files.analytics import analyze_transcript_task

                    result = analyze_transcript_task.delay(file_uuid=file_uuid)
                    stats["analytics_dispatched"] += 1
                    stats["total_tasks_dispatched"] += 1
                    logger.info(
                        f"[Post-transcription recovery] Dispatched analytics task "
                        f"{result.id} for file {incomplete.media_file_id}"
                    )
                except (
                    Exception
                ) as e:  # boundary: per-item isolation, counted in stats[dispatch_errors]
                    stats["dispatch_errors"] += 1
                    logger.exception(
                        f"[Post-transcription recovery] Failed to dispatch analytics "
                        f"for file {incomplete.media_file_id}: {e}"
                    )

            # 2. Speaker identification (before summary so names are available)
            if incomplete.missing_speaker_id:
                try:
                    from app.tasks.speakers.speaker_identification_task import (
                        identify_speakers_llm_task,
                    )

                    result = identify_speakers_llm_task.delay(file_uuid=file_uuid)
                    stats["speaker_id_dispatched"] += 1
                    stats["total_tasks_dispatched"] += 1
                    logger.info(
                        f"[Post-transcription recovery] Dispatched speaker ID task "
                        f"{result.id} for file {incomplete.media_file_id}"
                    )
                except (
                    Exception
                ) as e:  # boundary: per-item isolation, counted in stats[dispatch_errors]
                    stats["dispatch_errors"] += 1
                    logger.exception(
                        f"[Post-transcription recovery] Failed to dispatch speaker ID "
                        f"for file {incomplete.media_file_id}: {e}"
                    )

            # 3. Summarization
            if incomplete.missing_summary:
                try:
                    from app.services.summaries.summary_template_resolution import (
                        template_for_redispatch,
                    )
                    from app.tasks.summaries.summarization import summarize_transcript_task

                    media_file = summary_files.get(incomplete.media_file_id)
                    result = summarize_transcript_task.delay(
                        file_uuid=file_uuid,
                        prompt_uuid=(
                            template_for_redispatch(db, media_file) if media_file else None
                        ),
                    )
                    stats["summaries_dispatched"] += 1
                    stats["total_tasks_dispatched"] += 1
                    logger.info(
                        f"[Post-transcription recovery] Dispatched summary task "
                        f"{result.id} for file {incomplete.media_file_id}"
                    )
                except (
                    Exception
                ) as e:  # boundary: per-item isolation, counted in stats[dispatch_errors]
                    stats["dispatch_errors"] += 1
                    logger.exception(
                        f"[Post-transcription recovery] Failed to dispatch summary "
                        f"for file {incomplete.media_file_id}: {e}"
                    )

            # 4. Topic extraction
            if incomplete.missing_topics:
                try:
                    from app.tasks.summaries.topic_extraction import extract_topics_task

                    result = extract_topics_task.delay(file_uuid=file_uuid, force_regenerate=False)
                    stats["topics_dispatched"] += 1
                    stats["total_tasks_dispatched"] += 1
                    logger.info(
                        f"[Post-transcription recovery] Dispatched topic extraction task "
                        f"{result.id} for file {incomplete.media_file_id}"
                    )
                except (
                    Exception
                ) as e:  # boundary: per-item isolation, counted in stats[dispatch_errors]
                    stats["dispatch_errors"] += 1
                    logger.exception(
                        f"[Post-transcription recovery] Failed to dispatch topics "
                        f"for file {incomplete.media_file_id}: {e}"
                    )

            # 5. Search indexing (chunk-level embeddings for neural search)
            if incomplete.missing_search_indexing:
                try:
                    from app.tasks.search.search_indexing_task import index_transcript_search_task

                    result = index_transcript_search_task.delay(
                        file_id=incomplete.media_file_id,
                        file_uuid=file_uuid,
                        user_id=incomplete.user_id,
                    )
                    stats["search_indexing_dispatched"] += 1
                    stats["total_tasks_dispatched"] += 1
                    logger.info(
                        f"[Post-transcription recovery] Dispatched search indexing task "
                        f"{result.id} for file {incomplete.media_file_id}"
                    )
                except (
                    Exception
                ) as e:  # boundary: per-item isolation, counted in stats[dispatch_errors]
                    stats["dispatch_errors"] += 1
                    logger.exception(
                        f"[Post-transcription recovery] Failed to dispatch search indexing "
                        f"for file {incomplete.media_file_id}: {e}"
                    )

        logger.info(
            f"[Post-transcription recovery] Processed {stats['files_processed']} files, "
            f"dispatched {stats['total_tasks_dispatched']} tasks "
            f"(analytics={stats['analytics_dispatched']}, "
            f"speaker_id={stats['speaker_id_dispatched']}, "
            f"summaries={stats['summaries_dispatched']}, "
            f"topics={stats['topics_dispatched']}, "
            f"search_indexing={stats['search_indexing_dispatched']}), "
            f"errors={stats['dispatch_errors']}"
        )

        return stats

    def recover_stuck_llm_tasks(self, db: Session, stuck_tasks: list[Task]) -> dict[str, int]:
        """Mark LLM tasks stuck in_progress for > 6 hours as failed.

        These tasks are abandoned (worker crash, network timeout) and need
        to be marked failed so recovery can retry them.

        Args:
            db: Database session
            stuck_tasks: List of stuck LLM tasks

        Returns:
            Dict with recovery statistics: tasks_marked_failed
        """
        stats = {"tasks_marked_failed": 0}

        for task in stuck_tasks:
            try:
                # `task.created_at` is nullable — the server_default only fires for an
                # INSERT that omits the column — and this is only a log line, so an
                # unknown creation time must not abort the sweep that marks the task failed.
                stuck_for = (
                    str(datetime.now(UTC) - task.created_at)
                    if task.created_at is not None
                    else "an unknown duration (created_at is NULL)"
                )
                logger.warning(
                    f"Marking stuck LLM task {task.id} ({task.task_type}) as failed - "
                    f"stuck in progress for {stuck_for}"
                )

                settle_task_row(
                    task,
                    TASK_STATUS_FAILED,
                    error_message="Task timeout - stuck in progress for > 6 hours",
                )
                stats["tasks_marked_failed"] += 1

            except Exception as e:  # boundary: per-item isolation in the recovery sweep
                logger.exception(f"Error marking stuck task {task.id} as failed: {e}")
                db.rollback()

        try:
            db.commit()
            if stats["tasks_marked_failed"] > 0:
                logger.info(f"Marked {stats['tasks_marked_failed']} stuck LLM tasks as failed")
        except SQLAlchemyError as e:
            logger.exception(f"Error committing stuck task recovery: {e}")
            db.rollback()
            return {"tasks_marked_failed": 0}

        return stats

    def recover_false_positive_failed_tasks(
        self, db: Session, false_positive_tasks: list[Task]
    ) -> dict[str, int]:
        """Reset tasks falsely marked failed by overly aggressive recovery.

        These tasks have error "Task recovered after being stuck in processing"
        but likely completed successfully. Reset to pending for automatic retry.

        Args:
            db: Database session
            false_positive_tasks: List of falsely failed tasks

        Returns:
            Dict with recovery statistics: tasks_reset
        """
        stats = {"tasks_reset": 0}

        candidates: dict[str, Task] = {}
        messages: dict[str, str] = {}
        claimed_steps: set[tuple[int | None, str]] = set()
        for task in false_positive_tasks:
            try:
                logger.info(
                    f"Resetting false-positive failed task {task.id} ({task.task_type}) to pending"
                )

                # Track recovery attempts to prevent infinite loop. The counter survives the
                # next stuck-task failure because recover_stuck_task carries it forward.
                current_attempts = _recovery_attempts(task.error_message)

                if current_attempts >= 2:
                    logger.warning(
                        f"Task {task.id} has been reset {current_attempts} times, "
                        f"marking as permanently failed"
                    )
                    task.error_message = (
                        f"Permanently failed after {current_attempts} recovery attempts"
                    )
                    continue

                # One row per file and step: the first reopens, a later one would only find
                # the slot taken.
                step = (task.media_file_id, str(task.task_type))
                if task.media_file_id is not None and step in claimed_steps:
                    logger.info(
                        f"Not resetting task {task.id} ({task.task_type}): another row of the "
                        f"same step is being reset for file {task.media_file_id}"
                    )
                    continue
                claimed_steps.add(step)
                candidates[str(task.id)] = task
                messages[str(task.id)] = f"{RECOVERY_ATTEMPT_MARKER}{current_attempts + 1}_reset"

            except Exception as e:  # boundary: per-item isolation in the recovery sweep
                logger.exception(f"Error resetting false-positive task {task.id}: {e}")
                db.rollback()

        # A newer run of a step may hold the file's one active slot (v448, issue #1185) or may
        # have completed already; then that old row is simply not reopened (the supersede
        # sweep would only fail it again).
        try:
            reopened = reopen_pending_if_slot_free(db, messages)
        except Exception as e:  # boundary: the sweep goes on to its commit
            logger.exception(f"Error resetting false-positive tasks: {e}")
            db.rollback()
            reopened = set()
        for task_id, task in candidates.items():
            if task_id in reopened:
                db.expire(task)
                stats["tasks_reset"] += 1
            else:
                logger.info(
                    f"Not resetting task {task_id} ({task.task_type}): a newer run of the "
                    f"same step is active or has completed for file {task.media_file_id}"
                )

        try:
            db.commit()
            if stats["tasks_reset"] > 0:
                logger.info(f"Reset {stats['tasks_reset']} false-positive failed tasks")
        except SQLAlchemyError as e:
            logger.exception(f"Error committing false-positive task recovery: {e}")
            db.rollback()
            return {"tasks_reset": 0}

        return stats
