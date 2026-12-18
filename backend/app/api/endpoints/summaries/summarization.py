"""
API endpoints for transcript summarization and related functionality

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
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from fastapi import Query
from fastapi import Request
from fastapi.responses import Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.summaries.prompts_access import require_usable_prompt_uuid
from app.api.hold_refusal import refuse_if_frozen
from app.api.hold_refusal import refuse_reprocess_if_held
from app.auth.audit_events import AuditEventType
from app.core.enums import LLMTask
from app.core.exceptions import DomainError
from app.core.llm_providers import env_model_name
from app.db.base import get_db
from app.legal.processing_gate import require_processing_allowed_for_file
from app.models.media import MediaFile
from app.models.user import User
from app.schemas.summary import SpeakerIdentificationResponse
from app.schemas.summary import SummaryResponse
from app.schemas.summary import SummaryTaskRequest
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.audit.content_audit import record_file_event
from app.services.holds.hold_guard import DESTROY_DERIVED_REFUSAL
from app.services.llm.llm_service import is_llm_available
from app.services.llm.llm_settings_outage import llm_settings_outage_as_503
from app.services.summaries.file_summary_writes import clear_summary_columns
from app.services.summaries.summary_export_service import VALID_SUMMARY_EXPORT_FORMATS
from app.services.summaries.summary_export_service import SummaryExportLabels
from app.services.summaries.summary_export_service import build_summary_export
from app.services.summaries.summary_in_flight import mark_summary_dispatch_failed
from app.services.summaries.summary_in_flight import mark_summary_queued
from app.services.summaries.summary_in_flight import summary_in_flight
from app.services.summaries.summary_template_resolution import template_is_outdated
from app.services.transcripts.transcript_segment_queries import file_has_transcript
from app.tasks.speakers.speaker_identification_task import identify_speakers_llm_task
from app.tasks.summaries.summarization import summarize_transcript_task
from app.utils.content_disposition import attachment_header
from app.utils.download_names import download_base_name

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
    """
    Trigger AI-powered summarization for a transcript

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
    require_processing_allowed_for_file(db, media_file)
    refuse_if_frozen(db, int(media_file.id), actor=current_user, action="summary_generate")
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

        media_file = db.get(MediaFile, file_id)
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


@router.get("/{file_uuid}/summary", response_model=SummaryResponse)
def get_file_summary(
    file_uuid: str = Path(..., description="UUID of the media file"),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> SummaryResponse:
    """
    Retrieve the latest AI-generated summary for a file

    Returns the most recent structured summary with BLUF format,
    including speaker analysis, action items, decisions, and more.

    **Source: ``media_file.summary_data``, and only that.** The summarization task
    writes the column and the column is what the file page renders; the retired
    ``transcript_summaries`` index held a byte-for-byte copy that this handler
    used to prefer (#67).

    **Response includes:**
    - Complete BLUF-formatted summary
    - Processing metadata (provider, model, timing)
    """
    media_file = get_file_by_uuid_with_permission(
        db, file_uuid, current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )

    if not media_file.summary_data:
        raise HTTPException(
            status_code=404,
            detail="No summary available for this file. Please generate one first.",
        )

    # Flexible structure — a custom prompt may produce any JSON, so nothing is
    # normalized on the way out.
    return SummaryResponse(
        file_id=UUID(str(media_file.uuid)),
        filename=media_file.title or media_file.filename,
        summary_data=_redacted_summary(
            db,
            current_user,
            dict(media_file.summary_data),
            organization_id=ctx.org_id,
            media_file=media_file,
            bypass=ctx.bypass,
        ),
        summary_schema_version=media_file.summary_schema_version,
        template_outdated=template_is_outdated(db, media_file.summary_data),
    )


@router.get(
    "/{file_uuid}/summary/export",
    response_class=Response,
    dependencies=[Depends(refuse_under_support_grant)],
)
def export_summary(
    request: Request,
    file_uuid: str = Path(..., description="UUID of the media file"),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
    export_format: str = Query("md", alias="format"),
    title_label: str = Query("AI Summary"),
    executive_summary_label: str = Query("Executive Summary (BLUF)"),
    brief_summary_label: str = Query("Brief Summary"),
    major_topics_label: str = Query("Major Topics Discussed"),
    key_participants_label: str = Query("Key participants: {participants}"),
    importance_high_label: str = Query("HIGH"),
    importance_medium_label: str = Query("MED"),
    importance_low_label: str = Query("LOW"),
    action_items_label: str = Query("Action Items"),
    owner_label: str = Query("Owner"),
    due_date_label: str = Query("Due"),
    key_decisions_label: str = Query("Key Decisions"),
    speaker_analysis_label: str = Query("Speaker Analysis"),
    follow_up_items_label: str = Query("Follow-up Items"),
    disclaimer_label: str = Query("AI-generated summary - please verify important details."),
) -> Response:
    """Export the requesting user's masked summary as a downloadable/copyable document.

    This is issue #885's real fix. #885 was filed as a redaction bypass and the premise was
    wrong — this route calls the SAME ``_redacted_summary`` helper as ``GET .../summary``
    below, so there is exactly one masking implementation for both. The actual defects were
    client-side: ``SummaryModal.svelte``'s clipboard-copy serializer dropped the action-items
    and speaker-analysis sections, and it was the last client-side re-serialization of server
    data left in the SPA. See ``summary_export_service``'s module docstring for the full
    argument.

    ⚠️ **Three things this route deliberately does NOT do — do not "fix" their absence:**

    - **No ``redact``/reveal query parameter.** There is no cached-artifact analog of the
      transcript's owner "show original" toggle here, so there is nothing for an
      ``export_locked`` floor to lock — adding a reveal parameter would CREATE the exact
      redaction-bypass vulnerability #885 mistakenly believed already existed.
    - **No ``_redaction_pending``/409 gate.** That gate exists because the transcript path
      masks from CACHED spans that a redaction scan produces asynchronously — before the scan
      finishes there is nothing to apply. A summary is masked by LIVE detection over
      LLM-authored prose (``mask_summary``) every time it is read; there is no cached artifact
      whose absence a 409 would need to protect.
    - **No ``audit_unredacted_reveal`` call.** It early-returns whenever the reveal set is
      empty, and this route never computes one (see the first bullet) — calling it here would
      be dead code recording an event that never happens. (The export itself IS recorded, as
      ``content.export``, when content auditing is on.)
    """
    fmt = export_format.lower()
    if fmt not in VALID_SUMMARY_EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail=f"Unsupported export format: {export_format}")

    media_file = get_file_by_uuid_with_permission(
        db, file_uuid, current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )

    if not media_file.summary_data:
        raise HTTPException(
            status_code=404,
            detail="No summary available for this file. Please generate one first.",
        )

    masked = _redacted_summary(
        db, current_user, dict(media_file.summary_data), organization_id=ctx.org_id
    )

    labels = SummaryExportLabels(
        title=title_label,
        executive_summary=executive_summary_label,
        brief_summary=brief_summary_label,
        major_topics=major_topics_label,
        key_participants=key_participants_label,
        importance_high=importance_high_label,
        importance_medium=importance_medium_label,
        importance_low=importance_low_label,
        action_items=action_items_label,
        owner=owner_label,
        due_date=due_date_label,
        key_decisions=key_decisions_label,
        speaker_analysis=speaker_analysis_label,
        follow_up_items=follow_up_items_label,
        disclaimer=disclaimer_label,
    )

    try:
        content = build_summary_export(masked, export_format=fmt, labels=labels)
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged (issue #431's guard) — nothing in
        # build_summary_export raises one today, but the broad handler below would report
        # any that appeared as a 500.
        raise
    except ValueError as e:
        # Fixed literal, not str(e) (issue #859/#891): `export_format` is already validated
        # against VALID_SUMMARY_EXPORT_FORMATS above, so this branch is believed unreachable in
        # practice, but the whole-tree exception-echo gate does not grant an exemption for
        # "probably unreachable" — the site is fixed rather than allowlisted.
        logger.exception("Unexpected ValueError building summary export for file %s", file_uuid)
        raise HTTPException(status_code=400, detail="Invalid summary export request.") from e
    except Exception as e:
        logger.exception("Failed to generate summary export for file %s", file_uuid)
        raise HTTPException(status_code=500, detail="Failed to generate summary export.") from e

    # A title is a whole name; only a file name has an extension to drop.
    base_filename = media_file.title or download_base_name(
        media_file.filename or str(media_file.uuid), live=bool(media_file.live)
    )
    filename = f"{base_filename}-summary.{fmt}"

    record_file_event(
        db,
        request,
        event=AuditEventType.CONTENT_EXPORT,
        actor=current_user,
        file=media_file,
        details={"surface": "summary", "format": fmt, "file_count": 1},
        dedup=False,
        bypass=ctx.bypass,
    )
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": attachment_header(filename),
            "Content-Length": str(len(content.encode("utf-8"))),
        },
    )


def _redacted_summary(
    db: Session,
    current_user: User,
    summary_data: dict[str, Any],
    organization_id: int | None = None,
    *,
    media_file: MediaFile | None = None,
    bypass: PlatformBypass = PlatformBypass.none(),
) -> dict[str, Any]:
    """Apply the requesting user's redaction policy to a summary (#465).

    A summary is abstractive, so it restates in the model's own words whatever the
    transcript contained — a phone number the transcript view masks can appear
    verbatim in the BLUF. This surface had no masking at all, which also meant the
    admin ``redaction.force_*`` floor did not reach it.

    **Subject: the requesting user, not the file owner.** This is a *read* surface,
    and the precedent for read surfaces is bulk export (``693a16c1``, issue #85),
    which resolves ``current_user``. The owner is the right subject for *egress*
    decisions — ``redaction/llm_guard.py`` resolves the owner because sending
    their content to a third party is their data leaving — and this is not one.
    The two differ deliberately; inheriting whichever the surrounding code used is
    a documented trap here.

    ``get_file_by_uuid_with_permission`` admits share recipients, so the reader is
    routinely not the owner: a recipient whose own policy masks PII must not get an
    unmasked summary of a recording whose transcript they would see masked.

    Args:
        db: Request-scoped session.
        current_user: The reader whose policy governs.
        summary_data: A COPY of the stored column. Masking is never written back.

    Returns:
        The summary with every string leaf masked, or unchanged when the policy
        does not apply.

    Raises:
        HTTPException: 503 when the policy cannot be resolved or a detector feeding
            an enabled category could not run. Fail closed — the same disposition
            ``files/redaction_gate.py`` takes for a transcript it cannot mask.
    """
    from app.services.redaction.config import resolve_effective_config
    from app.services.redaction.summary_redaction import SummaryMaskingUnavailableError
    from app.services.redaction.summary_redaction import mask_summary

    try:
        if bypass.under_grant and media_file is not None:
            # Under a support-access grant the policy is the file OWNER's in the file's
            # tenant, so support sees what the tenant's own policy shows (issue #1122).
            cfg = resolve_effective_config(
                db, int(media_file.user_id), organization_id=media_file.organization_id
            )
        else:
            cfg = resolve_effective_config(db, current_user.id, organization_id=organization_id)
    except Exception as e:
        logger.exception("Failed to resolve redaction config; refusing the summary read")
        raise HTTPException(
            status_code=503,
            detail="Redaction policy is temporarily unavailable; summary withheld.",
        ) from e

    try:
        return mask_summary(summary_data, cfg)
    except SummaryMaskingUnavailableError as e:
        logger.warning("Summary masking unavailable; withholding the summary: %s", e)
        raise HTTPException(
            status_code=503,
            detail="Redaction is temporarily unavailable; summary withheld.",
        ) from e


# NOTE: ``POST /search`` (``POST /api/files/search``, full-text search over
# generated summaries) was removed here. It queried the ``transcript_summaries``
# OpenSearch index and nothing else, and that index is retired (#67) — grounding
# moved to the digest plane in the v6 ``transcript_chunks`` index and the
# displayed summary was always ``media_file.summary_data``. Left mounted over an
# index no longer written it would have answered ``200 {"hits": [], "total": 0}``
# forever, which reads as "no matches" rather than "this feature is gone" — the
# failure mode this repo keeps finding. It had no frontend caller (it was tracked
# as an unverified xfail in ``test_route_has_a_caller.py``); an operator or agent
# calling it now gets a 404. Searching summaries over the PostgreSQL column is a
# real feature, but it is a new implementation rather than a rescue of this one.


# NOTE: A ``GET /analytics`` handler (summary analytics) was removed here. Mounted
# under the ``/files`` prefix it resolved to ``GET /api/files/analytics``, which is
# permanently shadowed by the files router's earlier ``GET /api/files/{file_uuid}``
# (UUID-typed) route → the literal ``analytics`` segment 422'd and the handler never
# ran. It had no frontend caller. Its service method
# (``OpenSearchSummaryService.get_summary_analytics``) was kept at the time for a
# future correctly-mounted endpoint; it aggregated over the now-retired
# ``transcript_summaries`` index and went with it (#67).


@router.post(
    "/{file_uuid}/identify-speakers",
    response_model=SpeakerIdentificationResponse,
    dependencies=[Depends(refuse_under_support_grant)],
)
async def identify_speakers(
    file_uuid: str = Path(..., description="UUID of the media file"),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> SpeakerIdentificationResponse:
    """
    Generate LLM-based speaker identification suggestions

    Uses AI analysis to provide speaker identification suggestions based on:
    - Content analysis and expertise areas
    - Role indicators and decision-making patterns
    - Speech patterns and language usage
    - Context clues and references

    **Important Notes:**
    - Suggestions are NOT automatically applied
    - Users must manually review and approve suggestions
    - Confidence scores indicate reliability
    - Cross-references with known speaker profiles

    **Analysis Process:**
    1. Analyzes conversation content for role indicators
    2. Compares against known speaker profiles
    3. Generates confidence-scored predictions
    4. Provides reasoning and evidence for each suggestion

    **Use Cases:**
    - Help identify speakers in large meetings
    - Suggest matches with existing speaker profiles
    - Provide context clues for manual identification
    """
    # The checks and the dispatch run through ``run_in_threadpool``, and the request
    # transaction is released before the provider health check: only that check is
    # awaited on the event loop (FastAPI, "Concurrency and async / await").
    user_id = int(current_user.id)
    file_id, file_ref, speaker_count = await run_in_threadpool(
        _identify_speakers_preconditions, db, file_uuid, current_user, ctx
    )

    # Check the connection of the task the worker resolves its provider for, not the summary's.
    with llm_settings_outage_as_503():
        llm_available = await is_llm_available(user_id=user_id, task=LLMTask.SPEAKER_SUGGESTIONS)
    if not llm_available:
        raise HTTPException(
            status_code=503,
            detail="AI speaker identification is currently unavailable. Please configure an LLM provider or check your server configuration. You can still manually update speaker names.",
        )

    try:
        # Start speaker identification task (a broker publish: off the loop too)
        task = await run_in_threadpool(
            lambda: identify_speakers_llm_task.delay(file_uuid=file_uuid)
        )

        logger.info(f"Started speaker identification task {task.id} for file {file_id}")

        return SpeakerIdentificationResponse(
            message="Speaker identification task started",
            task_id=task.id,
            file_id=UUID(file_ref),
            speaker_count=speaker_count,
        )

    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.error(
            "Failed to start speaker identification for file %s: %s", file_id, e, exc_info=True
        )
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e


def _identify_speakers_preconditions(
    db: Session, file_uuid: str, current_user: User, ctx: RequestContext
) -> tuple[int, str, int]:
    """Refuse a request the file cannot take; return ``(id, uuid, speaker count)``, release."""
    # Verify file exists and belongs to user (tenant-gated via ctx.org_id)
    media_file = get_file_by_uuid_with_permission(
        db,
        file_uuid,
        current_user.id,
        bypass=ctx.bypass,
        organization_id=ctx.org_id,
        min_permission="editor",
    )
    require_processing_allowed_for_file(db, media_file)
    refuse_if_frozen(db, int(media_file.id), actor=current_user, action="identify_speakers")

    # Check if file has speakers to identify
    if not media_file.speakers:
        raise HTTPException(status_code=400, detail="No speakers found in this file to identify")
    result = (int(media_file.id), str(media_file.uuid), len(media_file.speakers))
    db.close()
    return result


@router.delete("/{file_uuid}/summary")
def delete_summary(
    file_uuid: str = Path(..., description="UUID of the media file"),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """
    Delete a file's summary

    Clears ``summary_data`` — the summary itself — and, on a deployment upgraded
    across #67, the vestigial ``summary_opensearch_id`` pointer into the retired
    ``transcript_summaries`` index. Nothing new ever sets that column; the
    documents it pointed at are swept by file deletion and GDPR erasure
    (``services/file_cleanup_service.py``) until an operator drops the index.
    """
    media_file = get_file_by_uuid_with_permission(
        db,
        file_uuid,
        current_user.id,
        bypass=ctx.bypass,
        organization_id=ctx.org_id,
        min_permission="editor",
    )
    file_id = int(media_file.id)
    response_uuid = str(media_file.uuid)

    # A held file's summary is only rebuilt by reprocessing, which the hold refuses.
    refuse_reprocess_if_held(
        db, file_id, actor=current_user, action="summary_delete", message=DESTROY_DERIVED_REFUSAL
    )

    columns: list[str] = []
    if media_file.summary_data:
        columns.append("summary_data")
    if media_file.summary_opensearch_id:
        columns.append("summary_opensearch_id")

    if not columns:
        raise HTTPException(status_code=404, detail="No summary found to delete")

    try:
        clear_summary_columns(db, file_id, columns)
        db.commit()
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. Nothing in the block above
        # raises one today, but the broad handler below would report any that
        # appeared as a 500 (issue #431) — and `test_http_exception_passthrough`
        # enforces the guard structurally, not by proving the block is safe.
        raise
    except Exception as e:
        logger.error("Failed to delete summary for file %s: %s", file_id, e, exc_info=True)
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        ) from e

    # Prune the OpenSearch summary plane to match the now-cleared column
    # (issue #963) — after commit, never from inside the transaction above.
    from app.tasks.search.search_file_field_tasks import index_file_summary

    index_file_summary.delay(file_id)

    logger.info(f"Deleted summary for file {file_id}")
    return {"message": "Summary deleted successfully", "file_id": response_uuid}
