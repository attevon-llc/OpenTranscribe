"""LLM summarization task.

**Three phases, and the split is load-bearing.** The DB session is open only for
the two short DB-only phases (read the transcript + settings, write the result)
and is **closed** across the slow middle phase: an LLM completion over a whole
transcript. That middle phase is multi-minute on a long file and, if the provider
stalls, is bounded only by the HTTP timeout.

**The result lands in ``media_file.summary_data`` and nowhere else (#67).** This
task used to mirror the same dict into a ``transcript_summaries`` OpenSearch
index and stamp the document id onto ``summary_opensearch_id``. That index is
retired — chat grounding moved to the digest plane in the v6 ``transcript_chunks``
index, and the file page always rendered the column — so a second copy bought a
versioning history nothing read, a second GDPR erasure surface, and a store that
could disagree with the column it was copied from.

Before the split, one ``session_scope`` wrapped the entire task body, so Postgres
sat ``idle in transaction`` for the whole provider round trip with its last
statement being the full ``transcript_segment`` SELECT below. Such a transaction
holds ACCESS SHARE on ``transcript_segment``, so every ``ALTER TABLE`` — i.e. any
Alembic upgrade, which dev runs automatically on backend startup — queues behind
it; it pins the vacuum horizon on the largest table in the product; and it
consumes a pool connection for its whole life. Measured: an NLP worker held one
for 1 h 26 m.

See ``app/tasks/CLAUDE.md`` ("The session-lifetime rule") and
``speaker_attribute_task.py`` for the worked example this follows.
"""

import logging
import time
from typing import Any

from celery.exceptions import Retry
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.enums import LLMTask
from app.core.enums import PostProcessingState
from app.core.enums import PostProcessingTask
from app.core.queues import NLPPriority
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.services.files.file_provenance import llm_facts
from app.services.files.file_provenance import record_stage
from app.services.files.file_route_queries import get_file_by_id
from app.services.files.post_processing_status import announce_started
from app.services.files.post_processing_status import report as report_post_processing
from app.services.files.post_processing_status import tracks_post_processing
from app.services.llm.llm_budget import notification_extra
from app.services.llm.llm_budget import refusal_of
from app.services.llm.llm_service import LLMConfigurationError
from app.services.llm.llm_service import LLMService
from app.services.llm.llm_usage import llm_usage_run
from app.services.redaction.llm_guard import RedactionNotReadyError
from app.services.redaction.llm_guard import defer_for_redaction
from app.services.redaction.llm_guard import ensure_prepared_for
from app.services.summaries.summary_envelope import ENVELOPE_SCHEMA_VERSION
from app.services.summaries.summary_envelope import LEGACY_SCHEMA_VERSION
from app.services.summaries.summary_envelope import ensure_envelope
from app.services.summaries.summary_task_queries import set_summary_failed
from app.services.summaries.summary_task_queries import set_summary_not_configured
from app.services.summaries.summary_template_resolution import template_stamp
from app.tasks.summaries.summarization_inputs import _load_summarization_inputs
from app.utils.task_utils import task_error_text

# Setup logging
logger = logging.getLogger(__name__)


def _llm_is_configured(user_id: int | None) -> bool:
    """Is an LLM provider available for this user?

    Called BEFORE the task announces any progress. ``_handle_no_llm_configured``
    deliberately sends no notification — having no provider is a deployment
    choice, not a per-file failure, and flagging it per file would bury real
    failures. But the task used to emit "Generating AI summary with LLM — 50%"
    and two frames before it, and only then discover there was nothing to call.
    With nothing terminal following, that left the notification panel pinned at
    50% on a file that was completely finished.

    Resolving availability first keeps the silence and removes the stranded
    frame. The service this opens is closed immediately; the summary path
    creates its own moments later, which costs one settings read and keeps
    ownership of the long-lived client in one place.
    """
    try:
        service = (
            LLMService.create_from_user_settings(user_id, task=LLMTask.SUMMARY)
            if user_id
            else LLMService.create_from_system_settings()
        )
    except LLMConfigurationError as unusable:
        # An active-but-broken config is "unavailable", never the system provider.
        logger.warning("Skipping AI summary for user %s: %s", user_id, unusable)
        return False
    if service is None:
        return False
    service.close()
    return True


def _handle_no_llm_configured(
    file_id: int, user_id: int, filename: str, task_id: str
) -> dict[str, Any]:
    """Handle case when no LLM provider is configured."""
    from app.services.jobs.task_status import update_task_status

    logger.info("No LLM provider configured - skipping AI summary generation")

    # The DB status is kept: the file detail page reads it to explain, in
    # context, why there is no summary. The push notification is not — having
    # no provider configured is a deployment choice rather than a task outcome,
    # so flagging it per file buries real failures under noise the user cannot
    # act on from a notification. A configured provider that errors or returns
    # nothing still notifies, which is the case worth surfacing.
    with session_scope() as db:
        set_summary_not_configured(db, file_id)
        update_task_status(db, task_id, "completed", progress=1.0, completed=True)

    logger.info(f"Transcription completed for file {filename} (no LLM summary generated)")
    # "skipped", not "success": nothing was summarized, and the post-processing status
    # reports this run as skipped rather than as a finished AI summary.
    return {
        "status": "skipped",
        "reason": "llm_not_configured",
        "file_id": file_id,
        "message": "Transcription completed successfully. AI summary not available - no LLM provider configured.",
    }


def _create_user_friendly_error(error_msg: str) -> str:
    """A fixed sentence for an exception message; the message itself is never returned."""
    lowered = error_msg.lower()
    # "timed out" as well as "timeout": ``LLMService`` raises "Request timed out after N
    # seconds", which contains neither "timeout" nor any other keyword below.
    if "timeout" in lowered or "timed out" in lowered:
        return "Request timed out. Try reducing video length or contact support."
    if "context" in lowered or "token" in lowered:
        return "Content too long for model. Try shorter videos or contact support."
    if "connection" in lowered or "network" in lowered:
        return "Network connection failed. Please try again."
    return "Unknown error occurred during summary generation"


def _mark_summary_failed(file_id: int) -> None:
    """Flip ``summary_status`` to ``failed`` in its own short transaction."""
    with session_scope() as db:
        set_summary_failed(db, file_id)


def _handle_llm_error(
    e: Exception,
    file_id: int,
    user_id: int,
    full_transcript: str,
    llm_provider: str | None,
    llm_model: str | None,
) -> None:
    """Handle LLM summarization errors.

    Opens its **own** short session rather than borrowing the caller's: the
    caller is mid-provider-call and holds no session by design.
    """
    refusal = refusal_of(e)
    if refusal is not None:
        # Refused by the token limits before anything was sent: a failed run with the
        # limit's code, never a "content too long" guess from the message text.
        logger.warning(f"AI summary for file {file_id} refused: {refusal.code} ({refusal.scope})")
        _mark_summary_failed(file_id)
        send_summary_notification(
            user_id, file_id, "failed", refusal.user_message, 0, extra=notification_extra(refusal)
        )
        raise refusal

    error_type = type(e).__name__
    error_msg = str(e)
    logger.error(f"LLM summarization failed with {error_type}: {error_msg}")
    logger.error(f"Full error details: {e!r}")
    logger.error(f"Transcript length: {len(full_transcript)} chars")
    logger.error(f"Provider: {llm_provider or 'unknown'}, Model: {llm_model or 'unknown'}")
    logger.error(f"User ID: {user_id}")

    _mark_summary_failed(file_id)

    detailed_error = _create_user_friendly_error(error_msg)
    send_summary_notification(
        user_id,
        file_id,
        "failed",
        f"AI summary generation failed: {detailed_error}",
        0,
    )

    raise Exception(
        f"LLM summarization failed: {detailed_error}. No fallback summary will be generated."
    ) from e


def _send_completion_notification(
    user_id: int,
    file_id: int,
    summary_data: dict[str, Any],
    message: str,
    duration_seconds: float | None = None,
) -> None:
    """Send completion notification with summary preview."""
    summary_preview = (
        summary_data.get("brief_summary")
        or summary_data.get("bluf")
        or "Summary generated successfully"
    )
    send_summary_notification(
        user_id,
        file_id,
        "completed",
        message,
        100,
        summary_data=summary_preview,
        duration_seconds=duration_seconds,
    )


def send_summary_notification(
    user_id: int,
    file_id: int,
    status: str,
    message: str,
    progress: int = 0,
    summary_data: dict[str, Any] | str | None = None,
    duration_seconds: float | None = None,
    extra: dict[str, Any] | None = None,
    db: Session | None = None,
) -> bool:
    """Send summary status notification via WebSocket."""
    from app.services.notifications.notification_service import send_task_notification

    extra = dict(extra or {})
    if status == "completed" and summary_data:
        extra["summary"] = summary_data
    if duration_seconds is not None:
        extra["duration_seconds"] = duration_seconds

    return send_task_notification(
        user_id,
        "summarization_status",
        status=status,
        message=message,
        file_id=file_id,
        progress=progress,
        extra=extra,
        db=db,
    )


def _generate_llm_summary(
    inputs: dict[str, Any],
    prompt_uuid: str | None = None,
) -> dict[str, Any] | None:
    """Phase 2 — generate the LLM summary.

    **No DB session is held here.**

    ``LLMService.create_from_user_settings`` opens (and closes) its own short
    session internally, which is exactly the shape the rule asks for: a callee
    that needs the DB opens its own scope rather than borrowing one that then
    spans the provider round trip.

    Returns the summary payload, or ``None`` when no LLM provider is configured.

    Raises:
        RedactionNotReadyError: the provider is remote but phase 1 masked the transcript
            for ``inputs["llm_egress"]`` local or none; the task defers and re-prepares.
    """
    start_time = time.time()
    llm_provider: str | None = None
    llm_model: str | None = None

    file_id = inputs["file_id"]
    user_id = inputs["user_id"]
    full_transcript = inputs["full_transcript"]
    output_language = inputs["output_language"]

    transcript_length = len(full_transcript)
    speaker_count = len(inputs["speaker_stats"]) if inputs["speaker_stats"] else 0
    logger.info(
        f"Starting LLM summary generation: {transcript_length} chars, {speaker_count} speakers"
    )
    logger.info(f"Estimated input tokens: {transcript_length // 3}")
    logger.info(f"LLM output language: {output_language}")

    if user_id:
        try:
            llm_service = LLMService.create_from_user_settings(user_id, task=LLMTask.SUMMARY)
        except LLMConfigurationError as unusable:
            logger.warning("Skipping AI summary for user %s: %s", user_id, unusable)
            return None
        logger.info(f"Attempted to load user LLM settings for user {user_id}")
    else:
        llm_service = LLMService.create_from_system_settings()
        logger.info("Attempted to load system LLM settings")

    if not llm_service:
        return None  # Signal that no LLM is configured
    try:
        # The transcript was masked for the provider phase 1 planned; never send it elsewhere.
        ensure_prepared_for(inputs.get("llm_egress"), llm_service.config, file_id=file_id)
    except RedactionNotReadyError:
        llm_service.close()
        raise

    llm_provider = llm_service.config.provider
    llm_model = llm_service.config.model
    inputs["llm_provenance"] = llm_facts(llm_service.config)
    logger.info(f"Using LLM: {llm_provider}/{llm_model}")
    logger.info(f"User context window: {llm_service.user_context_window} tokens")

    try:
        with llm_usage_run("summary", file_id=file_id):
            summary_data = llm_service.generate_summary(
                transcript=full_transcript,
                speaker_data=inputs["speaker_stats"],
                user_id=user_id,
                output_language=output_language,
                organization_context=inputs["organization_context"],
                prompt_uuid=prompt_uuid,
            )
    except Exception as e:
        _handle_llm_error(e, file_id, user_id, full_transcript, llm_provider, llm_model)
        raise  # unreachable — _handle_llm_error always raises
    finally:
        llm_service.close()

    processing_time = int((time.time() - start_time) * 1000)
    if "metadata" not in summary_data:
        summary_data["metadata"] = {}
    summary_data["metadata"]["processing_time_ms"] = processing_time
    summary_data["metadata"]["output_language"] = output_language
    # #464: the staleness key `chat/mapreduce.scope_digest_hits` compares
    # against `file_facts.source_fingerprint` before trusting this summary in
    # the map tier. Stamped unconditionally — a summary with no fingerprint is
    # exactly what a pre-#464 (legacy) summary looks like, and the map tier
    # treats "no fingerprint" as "stale" on purpose (self-healing rather than
    # trusted on faith).
    summary_data["metadata"]["source_fingerprint"] = inputs.get("source_fingerprint")
    logger.info(f"LLM summarization completed in {processing_time}ms")

    return summary_data


def _resolve_used_prompt(db: Any, user_id: int | None, prompt_uuid: str | None) -> Any:
    """The prompt row the summary was made with, or None when it cannot be told."""
    from app.services.summaries.prompt_manager import resolve_active_prompt_record

    try:
        return resolve_active_prompt_record(user_id or None, db, prompt_uuid)
    except SQLAlchemyError as outage:
        logger.warning(f"Could not resolve the summary's template: {outage}", exc_info=True)
        return None


def _shape_for_template(summary_data: dict[str, Any], prompt: Any) -> tuple[dict[str, Any], int]:
    """The summary as stored, and its ``summary_schema_version``.

    A curated template (``envelope_version`` set) gets the six envelope keys (schema 2); any
    other prompt's output is stored as the model wrote it (schema 1). Whichever template
    resolved is named in ``metadata.template``.
    """
    stored = summary_data
    version = LEGACY_SCHEMA_VERSION
    if prompt is not None and prompt.envelope_version:
        stored = ensure_envelope(summary_data)
        version = ENVELOPE_SCHEMA_VERSION
    if prompt is not None:
        stored = {
            **stored,
            "metadata": {**(stored.get("metadata") or {}), "template": template_stamp(prompt)},
        }
    return stored, version


def _persist_summary(
    file_id: int,
    user_id: int,
    task_id: str,
    summary_data: dict[str, Any],
    prompt_uuid: str | None,
    provenance: dict[str, Any] | None = None,
) -> float | None:
    """Phase 3 — write (short session, Postgres only).

    ``summary_data`` is the whole summary and the only copy of it (#67).

    Returns the just-finished task's wall-clock duration in seconds (issue
    #753's duration chip), or ``None`` if unavailable — see
    ``task_status.update_task_status``'s docstring for why it must be read
    here rather than reconstructed later.
    """
    from app.services.jobs.task_status import update_task_status_with_duration

    with session_scope() as db:
        media_file = get_file_by_id(db, file_id)
        if media_file is None:
            raise ValueError(f"Media file {file_id} disappeared during summarization")

        # Resolved once, for the stamp, the envelope decision and the usage count alike. A
        # lookup outage costs the stamp, never the summary.
        used_prompt = _resolve_used_prompt(db, user_id, prompt_uuid)
        stored, schema_version = _shape_for_template(summary_data, used_prompt)

        media_file.summary_data = stored
        media_file.summary_schema_version = schema_version
        media_file.summary_status = "completed"
        facts = dict(provenance or {})
        if used_prompt is not None:
            facts["template_uuid"] = str(used_prompt.uuid)
        if facts:
            record_stage(db, file_id, "summary", **facts)

        # Bump usage_count on the prompt actually used (best-effort; never
        # fail the task). Makes the shared library's usage ordering and the
        # "most used prompts" metric meaningful.
        if used_prompt is not None:
            try:
                from app.services.summaries.prompt_manager import increment_prompt_usage

                increment_prompt_usage(db, int(used_prompt.id))
            except SQLAlchemyError as usage_err:
                logger.warning(
                    f"Could not increment prompt usage_count: {usage_err}", exc_info=True
                )

        _task, duration_seconds = update_task_status_with_duration(
            db, task_id, "completed", progress=1.0, completed=True
        )
        return duration_seconds


def _handle_task_error(
    e: Exception, file_uuid: str, file_id: int | None, task_id: str
) -> dict[str, Any]:
    """Handle task-level errors in a short session of its own."""
    from app.services.access.uuid_helpers import get_file_by_uuid
    from app.services.jobs.task_status import update_task_status

    refusal = refusal_of(e)
    error_msg = refusal.code if refusal is not None else task_error_text(e)

    notify: tuple[int, int, str] | None = None
    try:
        with session_scope() as db:
            media_file = get_file_by_uuid(db, file_uuid)
            if media_file is not None:
                logger.error(
                    f"Media file details: ID={int(media_file.id)}, "
                    f"filename={media_file.filename!s}, user_id={int(media_file.user_id)}"
                )
                if str(media_file.summary_status) != "failed":
                    notify = (
                        int(media_file.user_id),
                        int(media_file.id),
                        refusal.user_message
                        if refusal is not None
                        else _create_user_friendly_error(error_msg),
                    )
                    media_file.summary_status = "failed"
            update_task_status(db, task_id, "failed", error_message=error_msg, completed=True)
    except Exception as cleanup_e:
        logger.error(
            f"Error during cleanup: {type(cleanup_e).__name__}: {cleanup_e}", exc_info=True
        )

    if notify is not None:
        user_id, notify_file_id, friendly = notify
        send_summary_notification(
            user_id,
            notify_file_id,
            "failed",
            f"AI summary generation failed: {friendly}",
            0,
            extra=notification_extra(refusal) if refusal is not None else None,
        )

    if refusal is not None:
        return {"status": "error", "error_code": refusal.code, "message": error_msg}
    return {"status": "error", "message": error_msg}


@celery_app.task(
    bind=True, name="ai.generate_summary", base=OneShotTask, priority=NLPPriority.USER_TRIGGERED
)
@tracks_post_processing(PostProcessingTask.SUMMARY, file_param="file_uuid", announce_start=False)
def summarize_transcript_task(
    self: Any,
    file_uuid: str,
    force_regenerate: bool = False,
    prompt_uuid: str | None = None,
) -> dict[str, Any]:
    """Generate a comprehensive summary of a transcript using LLM with structured BLUF format.

    This task runs AFTER speaker embedding matching has been completed to ensure
    accurate speaker information is available for summarization.

    Args:
        self: The bound Celery task instance.
        file_uuid: UUID of the MediaFile to summarize
        force_regenerate: If True, clear existing summaries before regenerating
        prompt_uuid: UUID of the summary prompt to use; ``None`` uses the user's default.
    """
    task_id = self.request.id
    file_id: int | None = None
    start_time = time.time()

    from app.legal.processing_gate import refusal_for_file
    from app.legal.processing_gate import skipped_result

    # The legal processing gate (backstop): an LLM summary is processing of the owner's file.
    refusal = refusal_for_file(file_uuid=file_uuid)
    if refusal is not None:
        logger.info(f"Summary of {file_uuid} refused: {refusal.message}")
        return skipped_result(refusal)

    from app.tasks.holds.hold_skip import file_is_frozen
    from app.tasks.holds.hold_skip import skipped_for_hold

    # A held file's summary is preserved as it was (legal-hold freeze): nothing is written,
    # ``summary_status`` included.
    if file_is_frozen(file_uuid=file_uuid):
        return skipped_for_hold("summarize_transcript_task", file_uuid=file_uuid)

    try:
        # Phase 1 — read (DB session open, Postgres only).
        inputs = _load_summarization_inputs(file_uuid, task_id, force_regenerate)
        if "early_result" in inputs:
            early_result: dict[str, Any] = inputs["early_result"]
            return early_result

        file_id = inputs["file_id"]
        user_id = inputs["user_id"]

        # Phase 2 — the slow phase. NO DB session is held from here until the
        # write below: an LLM completion over the whole transcript.
        # Resolve provider availability BEFORE announcing anything: the
        # not-configured path is deliberately silent, so a progress frame sent
        # ahead of it has nothing to close it out. See `_llm_is_configured`.
        if not _llm_is_configured(user_id):
            return _handle_no_llm_configured(file_id, user_id, inputs["filename"], task_id)
        announce_started(PostProcessingTask.SUMMARY, file_id=file_id)

        action = "regeneration" if force_regenerate else "generation"
        send_summary_notification(
            user_id, file_id, "processing", f"AI summary {action} started", 10
        )
        send_summary_notification(
            user_id, file_id, "processing", "Analyzing speakers and content", 30
        )
        logger.info(
            f"Generating LLM summary for file {inputs['filename']} "
            f"(length: {len(inputs['full_transcript'])} chars)"
        )
        send_summary_notification(
            user_id, file_id, "processing", "Generating AI summary with LLM", 50
        )

        summary_data = _generate_llm_summary(inputs, prompt_uuid)
        if summary_data is None:
            return _handle_no_llm_configured(file_id, user_id, inputs["filename"], task_id)

        # Phase 3 — write (DB session reopened, Postgres only).
        duration_seconds = _persist_summary(
            file_id, user_id, task_id, summary_data, prompt_uuid, inputs.get("llm_provenance")
        )

        # Rebuild the OpenSearch summary plane from what was just committed
        # (issue #963). Dispatched AFTER `_persist_summary`'s own session
        # committed — never from inside it, and never with the dict passed
        # along: `_index_summary_plane` re-reads `summary_data` from Postgres
        # itself, which is the whole anti-regression for #67.
        from app.tasks.search.search_file_field_tasks import index_file_summary

        index_file_summary.delay(file_id)
        # Declared before this task reports done, so the summary's index is never an
        # undeclared tail behind a "finished" summary.
        report_post_processing(
            PostProcessingTask.SUMMARY_INDEXING, PostProcessingState.QUEUED, file_id=file_id
        )

        _send_completion_notification(
            user_id,
            file_id,
            summary_data,
            "AI summary generation completed successfully",
            duration_seconds=duration_seconds,
        )

        logger.info("=== Summarization Task Completed Successfully ===")
        logger.info(f"Total processing time: {int((time.time() - start_time) * 1000)}ms")
        logger.info(f"Final summary data keys: {list(summary_data.keys())}")
        logger.info(f"Successfully generated comprehensive summary for file {inputs['filename']}")

        return {
            "status": "success",
            "file_id": file_id,
            "summary_data": {
                "bluf": summary_data.get("bluf", ""),
                "speakers_analyzed": len(inputs["speaker_stats"]),
                "processing_time_ms": summary_data["metadata"].get("processing_time_ms"),
            },
        }

    except Retry:
        # Celery signals deferral with an exception that subclasses Exception, so
        # the broad handler below would "handle" it and mark the summary failed.
        raise
    except RedactionNotReadyError as not_ready:
        # Detection hasn't cached spans yet. ``defer_for_redaction`` re-queues the
        # task (raising Retry) or, when waiting cannot help, re-raises — in which
        # case this is a terminal failure like any other.
        try:
            defer_for_redaction(self, not_ready)
        except Retry:
            raise
        except Exception as fatal:
            logger.exception(f"Error summarizing file {file_id}")
            return _handle_task_error(fatal, file_uuid, file_id, task_id)
        raise  # unreachable — defer_for_redaction always raises
    except Exception as e:
        logger.exception(f"Error summarizing file {file_id}")
        return _handle_task_error(e, file_uuid, file_id, task_id)
