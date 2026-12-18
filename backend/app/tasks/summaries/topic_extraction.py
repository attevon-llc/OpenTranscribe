"""Celery task for AI tag and collection suggestions.

Automatically generates AI-powered tag and collection suggestions from
transcripts after transcription completes. Only runs if an LLM provider
is configured for the user.

**Phased, and the split is load-bearing.** Every DB session in this module is
short and Postgres-only; the provider round trip runs with **none** open. This
was the seventh LLM-in-transaction instance and the same shape as the two that
were actively wedging the live database — one ``session_scope`` wrapped the whole
task body, so Postgres sat ``idle in transaction`` for the length of the LLM call
with a full ``transcript_segment`` SELECT as its last statement. Such a
transaction holds ACCESS SHARE on ``transcript_segment``, so it queues every
``ALTER TABLE`` (i.e. any Alembic upgrade, which dev runs on backend startup),
pins the vacuum horizon on the largest table in the product, and consumes a pool
connection for its whole life. Measured on ``ai.generate_summary``: 1 h 26 m.

It could not be fixed from this module alone: ``TopicExtractionService`` was
constructed with ``db=`` and both read the transcript and wrote the
``TopicSuggestion`` row through it, so the read/LLM/write split lives in
``services/topic_extraction_service.py`` and this module only feeds it plain data.

See ``app/tasks/CLAUDE.md`` ("The session-lifetime rule") and
``summarization.py`` for the worked example this follows.
"""

import logging
from typing import Any

from celery.exceptions import Retry
from kombu.exceptions import OperationalError as BrokerUnavailableError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.enums import LLMTask
from app.core.enums import PostProcessingTask
from app.core.exceptions import ResourceNotFoundError
from app.core.queues import NLPPriority
from app.core.redaction_config import EffectiveRedactionConfig
from app.core.task_policy import OneShotTask
from app.core.task_policy import TransientTask
from app.db.session_utils import session_scope
from app.services.files.post_processing_status import announce_started
from app.services.files.post_processing_status import tracks_post_processing
from app.services.llm.llm_budget import notification_extra
from app.services.llm.llm_budget import refusal_of
from app.services.llm.llm_usage import llm_usage_run
from app.services.redaction.llm_guard import LLMEgress
from app.services.redaction.llm_guard import RedactionNotReadyError
from app.services.redaction.llm_guard import defer_for_redaction
from app.services.redaction.llm_guard import planned_llm_egress
from app.services.redaction.llm_guard import resolve_llm_masking
from app.services.summaries.topic_extraction_service import TopicExtractionService
from app.tasks.holds.hold_skip import SKIPPED_LEGAL_HOLD
from app.utils.task_utils import task_error_text

logger = logging.getLogger(__name__)

_EXTRACTION_FAILED = "Failed to extract topics from transcript"
#: Stable code carried in task results and batch details; the exception text is logged only.
_EXTRACTION_ERROR_CODE = "topic_extraction_failed"
#: A database error is usually transient (a dropped connection, a pool timeout).
_DB_RETRY_COUNTDOWN_S = 30


def send_topic_extraction_notification(
    user_id: int,
    file_id: int,
    status: str,
    message: str,
    suggestion_id: str | None = None,
    duration_seconds: float | None = None,
    extra: dict[str, Any] | None = None,
    db: Session | None = None,
) -> bool:
    """Send AI suggestion extraction status notification via WebSocket."""
    from app.services.notifications.notification_service import send_task_notification

    extra = dict(extra or {})
    if status == "completed" and suggestion_id:
        extra["suggestion_id"] = suggestion_id
    if duration_seconds is not None:
        extra["duration_seconds"] = duration_seconds

    return send_task_notification(
        user_id,
        "topic_extraction_status",
        status=status,
        message=message,
        file_id=file_id,
        extra=extra,
        db=db,
    )


def _load_file_context(file_uuid: str) -> dict[str, Any]:
    """Phase 1a — identity read (short session, Postgres only).

    Returns **plain data only**; no ORM instance escapes. An escaping instance
    would lazy-load during the provider call and silently reopen a transaction.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    with session_scope() as db:
        media_file = get_file_by_uuid(db, file_uuid)
        if not media_file:
            raise ValueError(f"Media file with UUID {file_uuid} not found")
        return {
            "file_id": int(media_file.id),
            "user_id": int(media_file.user_id),
            "upload_batch_id": media_file.upload_batch_id,
        }


def _record_task_start(task_id: str, user_id: int, file_id: int) -> None:
    """Record the task as running (short session, Postgres only).

    ``create_task_record`` sets ``MediaFile.active_task_id`` — this task
    previously ran with no such tracking at all, so ``is_file_safe_to_delete``
    (file_retry.py) could not see it as live and a concurrent delete could run
    while topic/tag extraction was mid-write.

    Called only once a provider has been resolved. A run that skips for want of
    an LLM does no work, so it records no task: it used to create the row first
    and return early, leaving an ``in_progress`` row and ``active_task_id``
    behind on every dispatch, which the post-transcription sweep repeated for
    every file on every tick (issue #1017).
    """
    from app.utils.task_utils import create_task_record
    from app.utils.task_utils import update_task_status

    with session_scope() as db:
        create_task_record(db, task_id, user_id, file_id, "topic_extraction")
        update_task_status(db, task_id, "in_progress", progress=0.1)


def _resolve_masking(file_uuid: str) -> tuple[EffectiveRedactionConfig | None, LLMEgress]:
    """Phase 1b — the pre-LLM masking policy (short session, Postgres only).

    Returns ``(config, egress)``: the masking config, and where it was resolved for
    (``llm_guard.planned_llm_egress``), which phase 2 checks against the provider it
    builds before sending.

    Topic extraction posts the transcript to a third-party provider, so it honours
    ``redact_before_llm`` the same way summarization and speaker ID do. The config
    is a plain dataclass, so it travels safely out of this scope.

    Raises:
        RedactionNotReadyError: Detection has not cached spans yet. It propagates
            out of the scope, so the caller defers with **no session open** —
            ``defer_for_redaction`` dispatches a Celery task and must not run
            inside a transaction.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    with session_scope() as db:
        media_file = get_file_by_uuid(db, file_uuid)
        if not media_file:
            raise ValueError(f"Media file with UUID {file_uuid} not found")
        egress = planned_llm_egress(db, int(media_file.user_id), task=LLMTask.TOPICS)
        return resolve_llm_masking(db, media_file, egress=egress), egress


def _trigger_batch_grouping(user_id: int, upload_batch_id: int | None) -> None:
    """Dispatch batch grouping once every file in the batch has suggestions.

    Best-effort, in its own short session: the caller holds none by design.
    """
    if not upload_batch_id:
        return
    try:
        with session_scope() as db:
            from app.models.media import MediaFile
            from app.models.topic import TopicSuggestion
            from app.models.upload_batch import UploadBatch

            batch = db.query(UploadBatch).filter(UploadBatch.id == upload_batch_id).first()
            if not batch or batch.grouping_status != "pending":
                return

            batch_file_id_rows = (
                db.query(MediaFile.id).filter(MediaFile.upload_batch_id == batch.id).all()
            )
            batch_file_ids = [r[0] for r in batch_file_id_rows]
            completed_count = (
                db.query(TopicSuggestion)
                .filter(TopicSuggestion.media_file_id.in_(batch_file_ids))
                .count()
            )
            if completed_count < len(batch_file_ids) or len(batch_file_ids) < 2:
                return

            # Atomic compare-and-swap to prevent duplicate dispatches
            rows_updated = (
                db.query(UploadBatch)
                .filter(
                    UploadBatch.id == batch.id,
                    UploadBatch.grouping_status == "pending",
                )
                .update({"grouping_status": "processing"})
            )
            db.commit()
            if rows_updated > 0:
                from app.tasks.tags.auto_labeling import group_batch_files_task

                group_batch_files_task.delay(batch.id, user_id)
                logger.info(f"Triggered batch grouping for batch {batch.id}")
    except (SQLAlchemyError, BrokerUnavailableError) as e:
        logger.warning(f"Batch grouping check failed: {e}", exc_info=True)


def _mark_task_status(
    task_id: str, status: str, *, progress: float | None = None, error_message: str | None = None
) -> float | None:
    """Record the task's terminal status, opening its **own** short session.

    Best-effort and must never mask the caller's real outcome: a status-recording
    failure logs and is swallowed rather than raised, matching every other
    best-effort side path in this module (notifications, batch grouping).

    Returns the just-finished task's duration in seconds (issue #753), or
    ``None`` — callers sending a terminal notification must call this FIRST
    and thread the result through, since ``update_task_status`` clears the
    only record of the task's start time as part of this same call.
    """
    try:
        from app.utils.task_utils import update_task_status_with_duration

        with session_scope() as db:
            _task, duration_seconds = update_task_status_with_duration(
                db,
                task_id,
                status,
                progress=progress,
                error_message=error_message,
                completed=status in ("completed", "failed"),
            )
            return duration_seconds
    except SQLAlchemyError as status_err:
        logger.warning(
            f"Could not record topic-extraction task status: {status_err}", exc_info=True
        )
        return None


def _handle_task_error(e: Exception, file_uuid: str) -> dict[str, Any]:
    """Report a task-level failure, opening its **own** short session.

    The caller is mid-provider-call and holds no session by design. The notification is
    a fixed sentence: the exception text never reaches the client.
    """
    from app.services.access.uuid_helpers import get_file_by_uuid

    logger.error(f"Error extracting topics for file {file_uuid}: {task_error_text(e)}")
    # A token-limit refusal keeps its own code and sentence: it is not an extraction fault.
    refusal = refusal_of(e)

    try:
        with session_scope() as db:
            media_file = get_file_by_uuid(db, file_uuid)
            notify = (
                (int(media_file.user_id), int(media_file.id)) if media_file is not None else None
            )
    except (SQLAlchemyError, ResourceNotFoundError) as notify_err:
        # Log but don't raise - notification failures shouldn't mask the original error
        logger.warning(
            f"Failed to resolve file for topic extraction failure notice: {notify_err}",
            exc_info=True,
        )
        notify = None

    if notify is not None:
        try:
            send_topic_extraction_notification(
                user_id=notify[0],
                file_id=notify[1],
                status="failed",
                message=refusal.user_message if refusal is not None else _EXTRACTION_FAILED,
                extra=notification_extra(refusal) if refusal is not None else None,
            )
        except Exception as notify_err:  # best-effort: must not mask the original failure
            logger.warning(
                f"Failed to send topic extraction failure notification: {notify_err}",
                exc_info=True,
            )

    return {
        "status": "failed",
        "error": refusal.code if refusal is not None else _EXTRACTION_ERROR_CODE,
    }


@celery_app.task(
    bind=True,
    name="ai.extract_topics",
    base=TransientTask,
    priority=NLPPriority.AUTO_PIPELINE,
    max_retries=2,
)
@tracks_post_processing(PostProcessingTask.TOPICS, file_param="file_uuid", announce_start=False)
def extract_topics_task(self, file_uuid: str, force_regenerate: bool = False):
    """
    Extract AI tag and collection suggestions from a completed transcript.

    This task runs AFTER transcription has been completed. It's typically
    triggered automatically by the transcription workflow, but can also be
    manually triggered via the API.

    Args:
        file_uuid: UUID of the MediaFile to extract suggestions from
        force_regenerate: If True, re-extract even if suggestions exist

    Returns:
        dict: Contains status, suggestion_id, tag_count, and collection_count
    """
    task_id = self.request.id

    from app.legal.processing_gate import refusal_for_file
    from app.legal.processing_gate import skipped_result

    # The legal processing gate (backstop): LLM topic extraction processes the file.
    refusal = refusal_for_file(file_uuid=file_uuid)
    if refusal is not None:
        return skipped_result(refusal)

    from app.tasks.holds.hold_skip import file_is_frozen
    from app.tasks.holds.hold_skip import skipped_for_hold

    # A held file's suggestions are preserved as they were (legal-hold freeze).
    if file_is_frozen(file_uuid=file_uuid):
        return skipped_for_hold("extract_topics_task", file_uuid=file_uuid)

    try:
        # Phase 1a — read (DB session open, Postgres only).
        context = _load_file_context(file_uuid)
        file_id = context["file_id"]
        user_id = context["user_id"]

        logger.info(f"Starting topic extraction for file {file_id} (user {user_id})")

        # Resolve the LLM BEFORE announcing any work. Having no provider
        # configured is a deployment choice, not a task outcome: notifying
        # about it puts a warning on every file for something the user
        # already knows and cannot fix from a notification. Announcing
        # "Preparing AI analysis..." first made it worse — that notification
        # is progressive, so it sat unresolved until the second one replaced
        # it, giving two entries per file for work that never started.
        #
        # A genuine failure — a provider that IS configured but errors or
        # returns nothing — still notifies, which is the case worth flagging.
        #
        # No session is passed: the probe resolves the user's LLM config through
        # a short session of its own, and the extraction phases open theirs.
        extraction_service = TopicExtractionService.create_from_settings(user_id=user_id)

        if not extraction_service:
            logger.info(f"LLM not configured for user {user_id}, skipping topic extraction")
            return {
                "status": "skipped",
                "reason": "LLM not configured",
            }

        _record_task_start(task_id, user_id, file_id)
        announce_started(PostProcessingTask.TOPICS, file_id=file_id)

        # Phase 1b — read (DB session open, Postgres only).
        try:
            redaction_cfg, llm_egress = _resolve_masking(file_uuid)
        except RedactionNotReadyError as not_ready:
            defer_for_redaction(self, not_ready)
            raise  # unreachable — defer_for_redaction always raises

        # Send initial processing notification
        send_topic_extraction_notification(
            user_id=user_id,
            file_id=file_id,
            status="processing",
            message="Preparing AI analysis...",
        )

        # Send notification before LLM processing
        send_topic_extraction_notification(
            user_id=user_id,
            file_id=file_id,
            status="processing",
            message="Analyzing transcript with AI...",
        )

        # Create a notification callback for the service to use
        def notify_progress(message: str):
            send_topic_extraction_notification(
                user_id=user_id,
                file_id=file_id,
                status="processing",
                message=message,
            )

        # Phase 2 — the slow phase. NO DB session is held here: the service opens
        # a short read scope for the transcript, calls the provider with nothing
        # held, then reopens a short write scope for the TopicSuggestion row.
        try:
            with llm_usage_run("topics", file_id=file_id):
                result = extraction_service.extract_topics(
                    media_file_id=file_id,
                    force_regenerate=force_regenerate,
                    progress_callback=notify_progress,
                    redaction_cfg=redaction_cfg,
                    llm_egress=llm_egress,
                )
        except RedactionNotReadyError as not_ready:
            # The connection turned remote after phase 1b masked for local (or none).
            defer_for_redaction(self, not_ready)
            raise  # unreachable — defer_for_redaction always raises

        if not result:
            logger.error(f"{_EXTRACTION_FAILED} for file {file_id}")
            _mark_task_status(task_id, "failed", error_message=_EXTRACTION_FAILED)
            send_topic_extraction_notification(
                user_id=user_id,
                file_id=file_id,
                status="failed",
                message=_EXTRACTION_FAILED,
            )
            return {"status": "failed", "error": _EXTRACTION_FAILED}

        tag_count = result.tag_count
        collection_count = result.collection_count

        # Marked BEFORE the completion notification (issue #753): this is what
        # clears MediaFile.task_started_at, so its duration must be captured
        # here to be available at all — see _mark_task_status's docstring.
        duration_seconds = _mark_task_status(task_id, "completed", progress=1.0)

        # Send completion notification
        send_topic_extraction_notification(
            user_id=user_id,
            file_id=file_id,
            status="completed",
            message=f"Found {tag_count} tags and {collection_count} collections",
            suggestion_id=result.suggestion_uuid,
            duration_seconds=duration_seconds,
        )

        # Check if this file is part of a batch and trigger grouping.
        _trigger_batch_grouping(user_id, context["upload_batch_id"])

        logger.info(
            f"Successfully extracted {tag_count} tags and {collection_count} collections "
            f"for file {file_id}"
        )

        return {
            "status": "completed",
            "suggestion_id": result.suggestion_uuid,
            "tag_count": tag_count,
            "collection_count": collection_count,
        }

    except Retry:
        # Celery signals deferral with an exception that subclasses Exception,
        # so the handler below would otherwise report it as a failure.
        raise
    except SQLAlchemyError as e:
        if self.request.retries < self.max_retries:
            logger.warning(f"Database error extracting topics for {file_uuid}; retrying")
            raise self.retry(exc=e, countdown=_DB_RETRY_COUNTDOWN_S) from e
        _mark_task_status(task_id, "failed", error_message=task_error_text(e))
        return _handle_task_error(e, file_uuid)
    except Exception as e:
        logger.exception(f"Topic extraction failed for {file_uuid}")
        budget_refusal = refusal_of(e)
        _mark_task_status(
            task_id,
            "failed",
            error_message=budget_refusal.code if budget_refusal is not None else task_error_text(e),
        )
        return _handle_task_error(e, file_uuid)


@celery_app.task(
    bind=True, name="ai.extract_topics_batch", base=OneShotTask, priority=NLPPriority.ADMIN_BATCH
)
def batch_extract_topics_task(self, file_uuids: list[str], force_regenerate: bool = False):
    """
    Extract AI suggestions for multiple files in batch.

    Args:
        file_uuids: List of file UUIDs to process
        force_regenerate: If True, re-extract even if suggestions exist

    Returns:
        dict: Contains total, completed, failed, skipped counts and details for each file
    """
    completed = failed = skipped = 0
    details: list[dict[str, str | None]] = []

    # Dispatch each file as a separate Celery task so multiple workers
    # can process them in parallel instead of running sequentially in
    # this single worker.
    async_results = []
    for file_uuid in file_uuids:
        async_result = extract_topics_task.delay(file_uuid, force_regenerate)
        async_results.append((file_uuid, async_result))

    for file_uuid, async_result in async_results:
        try:
            result = async_result.get(timeout=600)  # 10 min per file

            if result["status"] == "completed":
                completed += 1
            elif result["status"] == "failed":
                failed += 1
            elif result["status"] in ("skipped", SKIPPED_LEGAL_HOLD):
                skipped += 1

            details.append(
                {
                    "file_uuid": file_uuid,
                    "status": result["status"],
                    "suggestion_id": result.get("suggestion_id"),
                    "error": result.get("error"),
                }
            )

        except Exception as e:
            logger.error(f"Error in batch processing file {file_uuid}: {e}", exc_info=True)
            failed += 1
            details.append(
                {
                    "file_uuid": file_uuid,
                    "status": "failed",
                    "error": _EXTRACTION_ERROR_CODE,
                }
            )

    logger.info(
        f"Batch topic extraction completed: {completed} succeeded, "
        f"{failed} failed, {skipped} skipped"
    )

    return {
        "total": len(file_uuids),
        "completed": completed,
        "failed": failed,
        "skipped": skipped,
        "details": details,
    }
