"""API endpoints for transcript summarization and related functionality.

Provides REST API access to AI-powered summarization features including
summary generation and speaker identification suggestions.

**PostgreSQL is the only store for a summary (#67).** These handlers used to
prefer a copy of ``media_file.summary_data`` held in a separate
``transcript_summaries`` OpenSearch index, falling back to the column when the
cluster was unreachable — two stores for one value, written in the same task, and
a cluster outage silently downgraded to the "fallback" with nothing
distinguishing that from having no summary. The index is retired: grounding for
chat moved to the digest plane inside the v6 ``transcript_chunks`` index
(``doc_type: "digest"``), and the *displayed* summary was always the column.
``POST /files/search`` went with it — it queried only that index.

That removed every OpenSearch hop from this module. The read/release/write phase
split these handlers carried existed **only** to keep those hops off the request
transaction, so it went with them — a ``db.close()`` between two Postgres
statements buys nothing and reads as though something slow happens in between.
The rule it followed still applies to anything reintroducing a slow call here;
see ``backend/app/tasks/CLAUDE.md``.
"""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.summaries.prompts_access import require_usable_prompt_uuid
from app.api.hold_refusal import refuse_if_frozen
from app.core.enums import LLMTask
from app.core.exceptions import DomainError
from app.core.llm_providers import env_model_name
from app.db.base import get_db
from app.legal.processing_gate import require_processing_allowed_for_file
from app.models.media import MediaFile
from app.models.user import User
from app.schemas.summary import SummaryTaskRequest
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.llm.llm_service import is_llm_available
from app.services.llm.llm_settings_outage import llm_settings_outage_as_503
from app.services.summaries.summary_in_flight import mark_summary_dispatch_failed
from app.services.summaries.summary_in_flight import mark_summary_queued
from app.services.summaries.summary_in_flight import summary_in_flight
from app.services.summaries.summary_trigger_queries import media_file_by_id
from app.services.transcripts.transcript_segment_queries import file_has_transcript
from app.tasks.summaries.summarization import summarize_transcript_task

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post(
    "/{file_uuid}/summarize",
    response_model=dict[str, Any],
    dependencies=[Depends(refuse_under_support_grant)],
)
async def trigger_summarization(
    file_uuid: str = Path(..., description="UUID of the media file to summarize"),
    request: SummaryTaskRequest = SummaryTaskRequest(),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Trigger AI-powered summarization for a transcript.

    This endpoint starts a background task to generate a comprehensive BLUF-format
    summary using your configured LLM provider (vLLM, OpenAI, Ollama, etc.).

    **Requirements:**
    - File must belong to the authenticated user
    - Transcript must be completed and available
    - Speaker embedding matching should be completed for best results

    **Process:**
    1. Validates file ownership and transcript availability
    2. Starts background Celery task for LLM summarization
    3. Returns task ID for progress tracking

    **Summary Format:**
    - **BLUF**: Bottom Line Up Front executive summary
    - **Speaker Analysis**: Talk time, key points, contributions
    - **Content Sections**: Time-based topic breakdown
    - **Action Items**: Assigned tasks with priorities and due dates
    - **Key Decisions**: Concrete decisions made
    - **Follow-up Items**: Future discussion points
    """
    # The checks, the reset and the dispatch run through ``run_in_threadpool``, and the
    # request transaction is released before the provider health check: only that check
    # is awaited on the event loop (FastAPI, "Concurrency and async / await").
    user_id = int(current_user.id)
    file_id, file_ref = await run_in_threadpool(
        _summarize_preconditions, db, file_uuid, request, current_user, ctx
    )

    # Check LLM availability before starting the task
    with llm_settings_outage_as_503():
        llm_available = await is_llm_available(user_id=user_id, task=LLMTask.SUMMARY)
    if not llm_available:
        raise HTTPException(
            status_code=503,
            detail="AI summarization is currently unavailable. Please configure an LLM provider or check your server configuration. You can still access all transcription features.",
        )

    return await run_in_threadpool(
        _start_summarization, db, file_uuid, file_id, file_ref, request, user_id
    )


def _summarize_preconditions(
    db: Session,
    file_uuid: str,
    request: SummaryTaskRequest,
    current_user: User,
    ctx: RequestContext,
) -> tuple[int, str]:
    """Refuse a summary request the file cannot take; return ``(id, uuid)``, release ``db``."""
    # Verify file exists and belongs to user (tenant-gated via ctx.org_id)
    media_file = get_file_by_uuid_with_permission(
        db,
        file_uuid,
        current_user.id,
        bypass=ctx.bypass,
        organization_id=ctx.org_id,
        min_permission="editor",
    )
    # The hold answers first, as it did before the takedown refusal joined the gate.
    refuse_if_frozen(db, int(media_file.id), actor=current_user, action="summary_generate")
    require_processing_allowed_for_file(db, media_file)
    file_id = int(media_file.id)

    # An explicit prompt must be one the caller may use (system, own, or shared within
    # the caller's tenant); the worker applies it as given.
    if request.prompt_uuid:
        require_usable_prompt_uuid(db, request.prompt_uuid, ctx)

    # Check if file has completed transcription
    if not file_has_transcript(db, file_id):
        raise HTTPException(
            status_code=400,
            detail="File must have completed transcription before summarization",
        )

    # Check system-wide disable (non-admin users blocked)
    if not ctx.bypass.user_is_admin:
        from app.services.summaries.summary_settings import is_summary_enabled_system

        if not is_summary_enabled_system(db):
            raise HTTPException(
                status_code=423,
                detail=(
                    "AI summary generation has been disabled by the system "
                    "administrator. Contact your admin to re-enable."
                ),
            )

    # One summary run per file at a time. Refused before anything is reset or dispatched, so a
    # repeated click costs no tokens and cannot clear the summary the first run is writing.
    if summary_in_flight(file_id):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "summary_in_progress",
                "message": "A summary is already being generated for this file.",
            },
        )

    # Per-file disabled status: manual trigger resets it (explicit user intent)
    if str(media_file.summary_status) == "disabled":
        media_file.summary_status = "pending"
        db.commit()
        logger.info(
            f"User manually triggered summary for file {file_id}; "
            f"resetting per-file disabled status"
        )
    file_ref = str(media_file.uuid)
    db.close()
    return file_id, file_ref


def _start_summarization(
    db: Session,
    file_uuid: str,
    file_id: int,
    file_ref: str,
    request: SummaryTaskRequest,
    user_id: int,
) -> dict[str, Any]:
    """Queue the summary (and its topic companion) and report what was started."""
    try:
        # Declared before the dispatch: a request that arrives next must already see it.
        mark_summary_queued(file_id, db)
        try:
            task = summarize_transcript_task.delay(
                file_uuid=file_uuid,
                force_regenerate=request.force_regenerate,
                prompt_uuid=request.prompt_uuid,
            )
        except Exception:
            # Without this the file would read as "summary queued" and refuse every retry.
            mark_summary_dispatch_failed(file_id, db)
            raise

        logger.info(
            f"Started summarization task {task.id} for file {file_id} (force_regenerate={request.force_regenerate})"
        )

        # Send queued notification immediately
        from app.tasks.summaries.summarization import send_summary_notification

        send_summary_notification(
            user_id,
            file_id,
            "queued",
            f"AI summary {'regeneration' if request.force_regenerate else 'generation'} has been queued for processing",
            db=db,
        )

        # A file transcribed before any LLM existed also never had topic extraction, so the
        # summary request fills that in when the owner's automatic setting allows it.
        from app.services.summaries.ai_insights_companion import TopicCompanion

        media_file = media_file_by_id(db, file_id)
        topic_extraction = (
            _queue_topic_companion(db, media_file, user_id)
            if media_file is not None
            else TopicCompanion.UNAVAILABLE.value
        )

        # Get LLM provider info for response
        from app.core.config import settings

        provider = settings.LLM_PROVIDER or "default"
        model = env_model_name(provider.lower()) or "default"

        return {
            "message": "Summarization task started",
            "task_id": task.id,
            "file_id": file_ref,  # Use UUID for frontend
            "provider": provider,
            "model": model,
            "topic_extraction": topic_extraction,
        }

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error(
            "Failed to start summarization task for file %s: %s", file_id, e, exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


def _queue_topic_companion(db: Session, media_file: MediaFile, user_id: int) -> str:
    """Topic extraction alongside the summary; its failure never fails the summary request."""
    from app.services.summaries.ai_insights_companion import TopicCompanion
    from app.services.summaries.ai_insights_companion import queue_topic_extraction_with_summary

    try:
        return queue_topic_extraction_with_summary(db, media_file, notify_user_id=user_id).value
    except Exception:
        logger.exception("Topic companion check failed for file %s", media_file.id)
        return TopicCompanion.UNAVAILABLE.value
