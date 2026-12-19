"""Read, export and delete a file's summary.

``POST /files/{file_uuid}/summarize`` (the trigger) lives in ``summarization``; the
PostgreSQL-only storage rule (#67) is described there.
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

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.api.hold_refusal import refuse_reprocess_if_held
from app.api.response_docs import body_response
from app.auth.audit_events import AuditEventType
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.models.media import MediaFile
from app.models.user import User
from app.schemas.summary import SummaryResponse
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.audit.content_audit import record_file_event
from app.services.holds.hold_guard import DESTROY_DERIVED_REFUSAL
from app.services.summaries.file_summary_writes import clear_summary_columns
from app.services.summaries.summary_export_service import VALID_SUMMARY_EXPORT_FORMATS
from app.services.summaries.summary_export_service import SummaryExportLabels
from app.services.summaries.summary_export_service import build_summary_export
from app.services.summaries.summary_template_resolution import template_is_outdated
from app.utils.content_disposition import attachment_header
from app.utils.download_names import download_base_name

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/{file_uuid}/summary", response_model=SummaryResponse)
def get_file_summary(
    file_uuid: str = Path(..., description="UUID of the media file"),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> SummaryResponse:
    """Retrieve the latest AI-generated summary for a file.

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
    responses=body_response("The summary as a Markdown download.", "text/markdown"),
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
        organization_id: The reader's tenant, whose policy applies.
        media_file: The file, when a support-access grant makes the owner's policy govern.
        bypass: The platform bypass of the request; a grant switches to the owner's policy.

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


@router.delete("/{file_uuid}/summary")
def delete_summary(
    file_uuid: str = Path(..., description="UUID of the media file"),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Delete a file's summary.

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
