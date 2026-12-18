"""The voiceprint-upgrade review queue (``/speaker-reviews``): list, and answer one review.

Thin handlers over ``services/voiceprint_upgrade/review_queue`` (who sees what, display fields)
and ``review_actions`` (the answer, through the existing identity services). A review the caller
may not see answers 404 like a missing one (#1213: never 403, so it is not an existence oracle).
An answer on a legally held file is refused with the standard hold 409 before anything is
written.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade_wire import ResolveReviewRequest
from app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade_wire import ResolveReviewResponse
from app.api.endpoints.voiceprint_upgrade.voiceprint_upgrade_wire import SpeakerReviewPage
from app.api.hold_refusal import refuse_if_frozen
from app.db.base import get_db
from app.services.access.request_context import RequestContext
from app.services.voiceprint_upgrade import review_actions
from app.services.voiceprint_upgrade import review_queue
from app.services.voiceprint_upgrade.review_queue import Viewer
from app.services.voiceprint_upgrade.vocab import ReviewAction

router = APIRouter()

#: The hold-refusal action each answer is audited under (``hold_guard.FREEZE_ACTIONS``).
_FREEZE_ACTION = {
    ReviewAction.KEEP: "speaker_verify",
    ReviewAction.ACCEPT: "speaker_link",
    ReviewAction.UNLINK: "speaker_link",
    ReviewAction.REEMBED: "speaker_update",
}


def _viewer(ctx: RequestContext) -> Viewer:
    return Viewer(
        id=int(ctx.user.id),
        tenant_org_id=ctx.org_id,
        admin_org_id=ctx.org_id if ctx.is_org_admin else None,
    )


@router.get("", response_model=SpeakerReviewPage)
def list_speaker_reviews(
    cursor: str | None = Query(None, description="next_cursor of the previous page"),
    limit: int = Query(review_queue.PAGE_DEFAULT, ge=1, le=review_queue.PAGE_MAX),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> SpeakerReviewPage:
    """Open reviews the caller may answer, newest first (own; an org admin's also the org's)."""
    return SpeakerReviewPage.build(review_queue.list_page(db, _viewer(ctx), cursor, limit))


@router.post("/{review_uuid}/resolve", response_model=ResolveReviewResponse)
def resolve_speaker_review(
    review_uuid: str,
    body: ResolveReviewRequest,
    request: Request,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ResolveReviewResponse:
    """Answer one review: keep, accept, unlink or reembed (only the actions the list offered).

    404: no such review, or not the caller's to answer. 409: already answered, the candidate
    was refused earlier or is gone, or the file is under a legal hold. 400: action not offered.
    """
    review = review_queue.visible_review(db, _viewer(ctx), review_uuid)
    refuse_if_frozen(
        db,
        review.media_file_id,
        actor=ctx.user,
        action=_FREEZE_ACTION[body.action],
        request=request,
    )
    result = review_actions.resolve(db, review, body.action, user_id=int(ctx.user.id))
    return ResolveReviewResponse.build(review.uuid, result)
