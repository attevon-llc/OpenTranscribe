"""A person's answer to a voiceprint-upgrade review, through the EXISTING identity services only.

No new write path (plan §5.3, ``services/speaker_matching/CLAUDE.md``):

* ``keep``   -> ``record_human_identity(origin=voiceprint_upgrade_review)`` when the speaker has
  a visible identity (a person confirmed it); for a ``rematch_disagrees`` the candidate is also
  recorded as refused (``record_unassignment(reason=rejected_by_user)``, the verify-reject
  rule), so no automatic path proposes it again. A speaker with no identity (a catch-up
  proposal, a single-window voice nobody named) only has its question closed.
* ``accept`` -> ``SpeakerMatchingService.assign_speaker_to_profile`` (the service
  ``assign-profile`` calls) with ``override_unassignment=False``: an earlier "not this person"
  wins and the answer is a 409 with a fixed message; then ``reconcile_speaker_impact``.
* ``unlink`` -> the unassign rule: ``detach_from_cluster`` from the profile's promoted clusters,
  ``unlink_from_profile`` and the profile blacklist (``record_unassignment``); then reconcile.
* ``reembed`` -> queues ``voiceprint_upgrade.reembed_speaker`` by name; the review stays open
  until a vector lands (that task closes it as ``kept``).

Every resolving action closes the review with a compare-and-set in the SAME commit as the
identity change (``repository.resolve_review``; ``False`` = already answered = 409), and
records exactly one ``speaker_identity_event`` when it changes an identity (the flush listener).
Autoflush is off, so the order is: read, compare-and-set, write, commit, then reconcile.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from app.core.celery import celery_app
from app.core.exceptions import ConflictError
from app.core.exceptions import InvalidInputError
from app.core.exceptions import ResourceNotFoundError
from app.models.speaker import Speaker
from app.services.access import permission_queries
from app.services.privacy.redact_view import PrivacyView
from app.services.speaker_matching.profiles import BLOCKED_FROM_PROFILE_MESSAGE
from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService
from app.services.speakers import speaker_lookup_queries
from app.services.speakers.speaker_cleanup import SpeakerImpact
from app.services.speakers.speaker_cleanup import capture_speaker_impact
from app.services.speakers.speaker_cleanup import profile_move_impact
from app.services.speakers.speaker_cleanup import raise_if_incomplete
from app.services.speakers.speaker_cleanup import reconcile_speaker_impact
from app.services.speakers.speaker_identity_moves import detach_from_cluster
from app.services.speakers.speaker_identity_moves import unlink_from_profile
from app.services.speakers.speaker_identity_rules import REASON_REJECTED
from app.services.speakers.speaker_identity_rules import record_unassignment
from app.services.speakers.speaker_identity_rules import speaker_blocked_from_profile
from app.services.speakers.speaker_rename_tracker import SpeakerRenameTracker
from app.services.voiceprint_upgrade import repository as repo
from app.services.voiceprint_upgrade.repository import review_display as display
from app.services.voiceprint_upgrade.repository.reviews import ReviewRow
from app.services.voiceprint_upgrade.review_queue import NOT_FOUND
from app.services.voiceprint_upgrade.review_queue import situation
from app.services.voiceprint_upgrade.vocab import ReviewAction
from app.services.voiceprint_upgrade.vocab import ReviewReason
from app.services.voiceprint_upgrade.vocab import ReviewResolution
from app.utils.speaker_identity_detail import ORIGIN_VOICEPRINT_UPGRADE_REVIEW
from app.utils.speaker_identity_source import record_human_identity

logger = logging.getLogger(__name__)

REEMBED_TASK = "voiceprint_upgrade.reembed_speaker"
ALREADY_ANSWERED = "This review has already been answered."
NOT_OFFERED = "This action is not offered for this review."
CANDIDATE_GONE = "The suggested profile is no longer available."


class ResolveOutcome(StrEnum):
    """What the answer did: closed the review, or queued a re-measure that may close it later."""

    RESOLVED = "resolved"
    REEMBED_QUEUED = "reembed_queued"


@dataclass(frozen=True)
class ResolveResult:
    """The answer's outcome and, when closed, the stored resolution."""

    outcome: ResolveOutcome
    resolution: ReviewResolution | None


def _close(db: Session, review: ReviewRow, resolution: ReviewResolution, user_id: int) -> None:
    """Compare-and-set the review closed, in the caller's transaction; 409 when already closed.

    Every caller runs it before its first write, so a refusal leaves nothing to roll back.
    """
    if not repo.resolve_review(db, review.id, resolution=resolution, user_id=user_id):
        raise ConflictError(ALREADY_ANSWERED)


def _keep(
    db: Session, review: ReviewRow, speaker: Speaker, has_identity: bool, user_id: int
) -> None:
    _close(db, review, ReviewResolution.KEPT, user_id)
    if has_identity:
        record_human_identity(speaker, user_id=user_id, origin=ORIGIN_VOICEPRINT_UPGRADE_REVIEW)
    if review.reason == ReviewReason.REMATCH_DISAGREES and review.candidate_profile_id:
        record_unassignment(
            db,
            [int(speaker.id)],
            against_speaker_ids=[],
            profile_id=int(review.candidate_profile_id),
            reason=REASON_REJECTED,
        )
    db.commit()


def _accept(db: Session, review: ReviewRow, speaker: Speaker, user_id: int) -> SpeakerImpact:
    candidate = int(review.candidate_profile_id or 0)
    exists, org_id = display.profile_organization(db, candidate)
    file_org = permission_queries.file_organization_id(db, speaker.media_file_id)
    if not exists or org_id != file_org:
        raise ConflictError(CANDIDATE_GONE)
    if speaker_blocked_from_profile(db, int(speaker.id), candidate):
        # Refused before anything is written; the assign service's own check is the backstop.
        raise ConflictError(BLOCKED_FROM_PROFILE_MESSAGE)
    old = int(speaker.profile_id) if speaker.profile_id is not None else None
    # Read before the write: afterwards nothing says which clusters averaged this voice.
    impact = profile_move_impact(db, int(speaker.id), old, candidate, voiceprints_enabled=True)
    impact.relabel_speaker_ids.add(int(speaker.id))
    _close(db, review, ReviewResolution.ACCEPTED, user_id)
    try:
        # Commits the link and the review's resolution together.
        SpeakerMatchingService(db).assign_speaker_to_profile(
            int(speaker.id),
            candidate,
            user_id=user_id,
            origin=ORIGIN_VOICEPRINT_UPGRADE_REVIEW,
            override_unassignment=False,
        )
    except ConflictError:
        db.rollback()
        raise
    return impact


def _unlink(db: Session, review: ReviewRow, speaker: Speaker, user_id: int) -> SpeakerImpact:
    if speaker.profile_id is None:  # offered only while linked
        raise InvalidInputError(NOT_OFFERED)
    old = int(speaker.profile_id)
    impact = capture_speaker_impact(db, [int(speaker.id)], removed=False, reindex=False)
    impact.relabel_speaker_ids.add(int(speaker.id))
    impact.profile_ids.add(old)
    _close(db, review, ReviewResolution.UNLINKED, user_id)
    tracker = SpeakerRenameTracker()
    for cluster in speaker_lookup_queries.clusters_promoted_to_holding(db, old, int(speaker.id)):
        impact |= detach_from_cluster(
            db, cluster, [speaker], blacklist=True, tracker=tracker, user_id=user_id
        )
    unlink_from_profile(db, [speaker], old, tracker, user_id=user_id)
    record_unassignment(db, [int(speaker.id)], against_speaker_ids=[], profile_id=old)
    db.commit()
    tracker.flush(db)
    return impact


def resolve(db: Session, review: ReviewRow, action: ReviewAction, *, user_id: int) -> ResolveResult:
    """Apply ``action`` to a review the caller may see (the API checked access and holds).

    Raises:
        InvalidInputError: the action is not offered for this review now (400).
        ConflictError: already answered, the candidate is refused or gone (409).
        ResourceNotFoundError: the speaker no longer exists (404).
        SpeakerCleanupIncompleteError: the change committed, an aggregate was not rebuilt (503).
    """
    if review.resolved_at is not None:
        raise ConflictError(ALREADY_ANSWERED)
    speaker = display.speaker_for_review(db, review.speaker_id)
    if speaker is None:
        raise ResourceNotFoundError(NOT_FOUND)
    voiceprints_on = PrivacyView(db).voiceprints(review.media_file_id).enabled
    sit = situation(review, speaker, voiceprints_on=voiceprints_on)
    if action not in sit.actions:
        raise InvalidInputError(NOT_OFFERED)
    if action is ReviewAction.REEMBED:
        celery_app.send_task(REEMBED_TASK, args=[review.speaker_uuid, review.uuid])
        return ResolveResult(ResolveOutcome.REEMBED_QUEUED, None)
    if action is ReviewAction.KEEP:
        _keep(db, review, speaker, sit.has_identity, user_id)
        return ResolveResult(ResolveOutcome.RESOLVED, ReviewResolution.KEPT)
    if action is ReviewAction.ACCEPT:
        impact = _accept(db, review, speaker, user_id)
        resolution = ReviewResolution.ACCEPTED
    else:
        impact = _unlink(db, review, speaker, user_id)
        resolution = ReviewResolution.UNLINKED
    raise_if_incomplete(reconcile_speaker_impact(db, impact))
    return ResolveResult(ResolveOutcome.RESOLVED, resolution)
