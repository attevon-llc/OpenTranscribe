"""The read side of the voiceprint-upgrade review queue: who sees what, and what they may answer.

Fat backend (``frontend/CLAUDE.md``): the API sends the speaker's label, the file title, the
profile names, the confidence as a percentage, the actions a person may take and a note saying
why; the SPA renders them. Everything voice-derived obeys the file's privacy switch the way
every other speaker read does (``privacy/redact_view``):

* while the file's voiceprints are off, the candidate and the score are withheld (a voice
  comparison produced both) and ``accept`` / ``reembed`` are not offered;
* the CURRENT identity is withheld exactly as ``hide_machine_identities`` withholds it
  (``utils/speaker_identity_source.hides_link`` / ``hides_name``); a person's own link stays.

**Who sees a review** (one rule, :meth:`Viewer.can_see`, used by the list, the banner and every
action): its owner, in the review's own tenant, and an organization admin of the review's
organization. Anything else answers 404 like a missing review (#1213: no existence oracle).
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.exceptions import InvalidInputError
from app.core.exceptions import ResourceNotFoundError
from app.services.privacy.redact_view import PrivacyView
from app.services.privacy.redact_view import canonical_speaker_label_for_row
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import review_display as display
from app.services.voiceprint_upgrade.repository.review_display import ReviewDisplayRow
from app.services.voiceprint_upgrade.repository.reviews import ReviewRow
from app.services.voiceprint_upgrade.repository.reviews import ReviewScope
from app.services.voiceprint_upgrade.vocab import ReviewAction
from app.services.voiceprint_upgrade.vocab import ReviewNote
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.utils.speaker_identity_source import hides_link
from app.utils.speaker_identity_source import hides_name
from app.utils.speaker_name_rules import is_assigned_speaker_name

PAGE_DEFAULT = 25
PAGE_MAX = 100
NOT_FOUND = "Review not found"
#: The existing speaker-preview route (``speaker_clusters.get_speaker_media_preview``); it
#: serves the speaker's OWNER only, so the URL is given to the owner only.
PREVIEW_ROUTE = "/api/speaker-clusters/speakers/{speaker_uuid}/media-preview"


@dataclass(frozen=True)
class Viewer:
    """The person asking, in their active tenant (``RequestContext``, resolved by the API).

    ``id`` and ``review_scope`` are what ``control.banner`` reads, so the banner counts exactly
    what the list shows.
    """

    id: int
    tenant_org_id: int | None
    admin_org_id: int | None = None

    @property
    def review_scope(self) -> ReviewScope:
        """Own reviews of the active tenant, plus the organization's when an admin of it."""
        return ReviewScope(
            owner_user_id=self.id,
            organization_ids=(self.admin_org_id,) if self.admin_org_id is not None else (),
            tenant_scoped=True,
            tenant_organization_id=self.tenant_org_id,
        )

    def can_see(self, review: ReviewRow) -> bool:
        """The owner in the review's tenant, or an admin of the review's organization."""
        own = review.owner_user_id == self.id and review.organization_id == self.tenant_org_id
        admin = self.admin_org_id is not None and review.organization_id == self.admin_org_id
        return own or admin


@dataclass(frozen=True)
class Situation:
    """What a person may answer to a review, and the note that says why."""

    actions: tuple[ReviewAction, ...]
    note: ReviewNote | None
    has_identity: bool


def situation(
    review: ReviewRow, speaker: ReviewDisplayRow | object, *, voiceprints_on: bool
) -> Situation:
    """The offered actions for a review of ``speaker`` as it is NOW (the one rule for both sides).

    * ``keep`` is always offered: it confirms a visible identity, and otherwise closes the
      question (a catch-up proposal: "not this person").
    * ``accept``: a ``rematch_disagrees`` candidate, while voiceprints are on.
    * ``reembed``: a ``low_quality`` voice the run could MEASURE (``confidence`` is its quality);
      a single-window voice has no figure and would come back the same, so it gets
      ``keep`` / ``unlink`` and the ``single_window`` note.
    * ``unlink``: the speaker has a visible profile link.
    """
    source = getattr(speaker, "identity_source", None)
    linked = getattr(speaker, "profile_id", None) is not None and not hides_link(
        source, voiceprints_on
    )
    named = is_assigned_speaker_name(getattr(speaker, "display_name", None)) and not hides_name(
        source, voiceprints_on
    )
    reason = ReviewReason(review.reason)
    actions = [ReviewAction.KEEP]
    note: ReviewNote | None = None
    if reason is ReviewReason.REMATCH_DISAGREES and review.candidate_profile_id is not None:
        if voiceprints_on:
            actions.append(ReviewAction.ACCEPT)
        if not linked:
            note = ReviewNote.PROPOSAL
    if reason is ReviewReason.LOW_QUALITY:
        if review.confidence is None:
            note = ReviewNote.SINGLE_WINDOW
        elif voiceprints_on:
            actions.insert(0, ReviewAction.REEMBED)
    if linked:
        actions.append(ReviewAction.UNLINK)
    if not voiceprints_on:
        note = ReviewNote.VOICEPRINTS_OFF
    return Situation(tuple(actions), note, linked or named)


@dataclass(frozen=True)
class ReviewView:
    """One review as a person sees it (the API's ``SpeakerReviewItem``)."""

    uuid: str
    reason: ReviewReason
    created_at: datetime
    speaker_uuid: str
    file_uuid: str
    file_title: str | None
    speaker_label: str
    current_profile_uuid: str | None
    current_profile_name: str | None
    candidate_profile_uuid: str | None
    candidate_profile_name: str | None
    confidence: float | None
    confidence_display: str | None
    actions: tuple[ReviewAction, ...]
    note: ReviewNote | None
    preview_url: str | None


@dataclass(frozen=True)
class ReviewPage:
    """A page of open reviews and the cursor of the next (``None`` at the end)."""

    items: list[ReviewView]
    next_cursor: str | None


def _uuid(value: str, *, error: type[Exception]) -> str:
    try:
        return str(uuid_pkg.UUID(str(value)))
    except ValueError:
        raise error(NOT_FOUND if error is ResourceNotFoundError else "Invalid cursor") from None


def visible_review(db: Session, viewer: Viewer, review_uuid: str) -> ReviewRow:
    """The review if ``viewer`` may see it; 404 for a missing, gone or another person's one."""
    review = repo.get_review(db, _uuid(review_uuid, error=ResourceNotFoundError))
    if review is None or not viewer.can_see(review):
        raise ResourceNotFoundError(NOT_FOUND)
    return review


def _percent(value: float | None) -> str | None:
    return None if value is None else f"{round(max(0.0, value) * 100)}%"


def _view(
    review: ReviewRow, row: ReviewDisplayRow, viewer: Viewer, privacy: PrivacyView
) -> ReviewView:
    voiceprints_on = privacy.voiceprints(review.media_file_id).enabled
    sit = situation(review, row, voiceprints_on=voiceprints_on)
    link_shown = row.profile_id is not None and not hides_link(row.identity_source, voiceprints_on)
    # A low_quality "confidence" is the voice's own quality, not a match score: the same rule.
    score = review.confidence if voiceprints_on else None
    own = row.file_user_id == viewer.id and row.file_organization_id == viewer.tenant_org_id
    return ReviewView(
        uuid=review.uuid,
        reason=ReviewReason(review.reason),
        created_at=review.created_at,
        speaker_uuid=review.speaker_uuid,
        file_uuid=review.media_file_uuid,
        file_title=row.file_title,
        speaker_label=canonical_speaker_label_for_row(row, privacy),
        current_profile_uuid=row.current_profile_uuid if link_shown else None,
        current_profile_name=row.current_profile_name if link_shown else None,
        candidate_profile_uuid=review.candidate_profile_uuid if voiceprints_on else None,
        candidate_profile_name=row.candidate_profile_name if voiceprints_on else None,
        confidence=score,
        confidence_display=_percent(score),
        actions=sit.actions,
        note=sit.note,
        preview_url=PREVIEW_ROUTE.format(speaker_uuid=review.speaker_uuid) if own else None,
    )


def list_page(db: Session, viewer: Viewer, cursor: str | None, limit: int) -> ReviewPage:
    """One page of the viewer's open reviews, newest first; ``cursor`` is the last item's uuid."""
    after = None
    if cursor:
        after = display.review_position(db, _uuid(cursor, error=InvalidInputError))
        if after is None:
            raise InvalidInputError("Invalid cursor")
    size = max(1, min(int(limit), PAGE_MAX))
    reviews = repo.list_reviews(db, viewer.review_scope, after, size)
    rows = display.review_display_rows(db, [r.id for r in reviews])
    privacy = PrivacyView(db)
    privacy.preload_files(r.media_file_id for r in reviews)
    items = [_view(r, rows[r.id], viewer, privacy) for r in reviews if r.id in rows]
    next_cursor = reviews[-1].uuid if len(reviews) == size else None
    return ReviewPage(items, next_cursor)
