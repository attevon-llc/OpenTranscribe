"""Profiles: assign a speaker, find a profile's occurrences."""

import logging
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy.orm import selectinload

from app.core.exceptions import ConflictError
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.services.access.permission_service import org_scope_pred
from app.services.files.file_availability import exclude_unavailable
from app.services.privacy.redact_view import PrivacyView
from app.services.privacy.redact_view import canonical_speaker_label_for_row
from app.services.speakers.speaker_profile_activity import touch_profile_interaction
from app.utils.speaker_identity_detail import ORIGIN_PROFILE_ASSIGNED
from app.utils.speaker_identity_source import MACHINE_IDENTITY_SOURCES
from app.utils.speaker_identity_source import record_human_identity

if TYPE_CHECKING:
    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

logger = logging.getLogger(__name__)

#: The fixed answer when a person earlier said this speaker is not this profile.
BLOCKED_FROM_PROFILE_MESSAGE = (
    "This speaker was earlier marked as not this person, so the profile cannot be assigned here."
)


def assign_speaker_to_profile(
    self: "SpeakerMatchingService",
    speaker_id: int,
    profile_id: int,
    confidence: float | None = None,
    *,
    user_id: int | None = None,
    origin: str = ORIGIN_PROFILE_ASSIGNED,
    override_unassignment: bool = True,
) -> Speaker:
    """
    Assign a speaker instance to a profile.

    Args:
        speaker_id: Speaker instance ID
        profile_id: Speaker profile ID
        confidence: Optional confidence score
        user_id: The person assigning it, recorded as who made the identity.
        origin: The human origin recorded (``speaker_identity_detail.HUMAN_ORIGINS``).
        override_unassignment: The caller named this profile for this speaker by hand, which
            lifts an earlier unassignment (``assign-profile``). ``False`` honours it instead:
            a blocked speaker raises :class:`ConflictError` and nothing is written (the
            voiceprint-upgrade review's ``accept`` answers a machine's proposal, not a person's
            own naming).

    Returns:
        Updated Speaker instance
    """
    speaker = self.db.query(Speaker).filter(Speaker.id == speaker_id).first()
    if not speaker:
        raise ValueError(f"Speaker {speaker_id} not found")

    # Captured before ANY write below (issue #605) — `confidence` alone can
    # move the canonical chunk-index label across the suggestion threshold
    # with no `display_name` write at all, the same shape as the other
    # writers of this field in this class (`_handle_speaker_match`,
    # `_handle_no_speaker_match`).
    before = canonical_speaker_label_for_row(speaker)

    # The user assigned this profile to this one speaker by hand: that overrides an
    # earlier unassignment from it (issue #1233). The profile embeddings it moves
    # between are rebuilt by the update task the endpoint queues.
    from app.services.speakers.speaker_identity_rules import lift_profile_blacklist
    from app.services.speakers.speaker_identity_rules import speaker_blocked_from_profile

    if override_unassignment:
        lift_profile_blacklist(self.db, int(speaker_id), int(profile_id))
    elif speaker_blocked_from_profile(self.db, int(speaker_id), int(profile_id)):
        raise ConflictError(BLOCKED_FROM_PROFILE_MESSAGE)
    touch_profile_interaction(self.db, [profile_id, speaker.profile_id], "human_link")
    speaker.profile_id = profile_id
    speaker.verified = True
    # before the tracker computes the "after" label
    record_human_identity(speaker, user_id=user_id, origin=origin)
    if confidence is not None:
        speaker.confidence = confidence

    self._rename_tracker.record(
        int(speaker.media_file_id) if speaker.media_file_id else None,
        before,
        canonical_speaker_label_for_row(speaker),
    )

    # Commit-then-flush, matching `process_speaker_segments`/
    # `process_speaker_embeddings_native` above: a rolled-back assignment
    # must never reach the chunk index, so the tracker flushes only after
    # this method's own write is durable. This is the sole write in the
    # call — the endpoint's own `db.commit()` right after this call is a
    # harmless no-op on an already-committed session.
    self.db.commit()
    self._rename_tracker.flush(self.db)
    return speaker


def find_speaker_occurrences(
    self: "SpeakerMatchingService",
    profile_id: int,
    user_id: int,
    *,
    include_quarantined: bool = False,
    organization_id: OrgScope = UNSCOPED,
) -> list[dict[str, Any]]:
    """
    Find all media files where a speaker profile appears.

    Args:
        profile_id: Speaker profile ID
        user_id: User ID
        include_quarantined: Admin "see all" — skip the takedown exclusion below.
        organization_id: Tenant gate on the occurrence's file (int = that org,
            None = personal files only, ``UNSCOPED`` = no gate).

    Returns:
        List of media file information
    """
    # Get all speaker instances for this profile. `Speaker.media_file_id` is never
    # NULL, so an inner join to `MediaFile` here drops no legitimate row — it only
    # exists to let the quarantine exclusion filter on it. Without this a taken-down
    # file's speaker kept appearing in a profile's occurrence list (filename, title,
    # upload time) even though the file itself 404s everywhere under `files/`.
    query = (
        self.db.query(Speaker)
        .join(MediaFile, Speaker.media_file_id == MediaFile.id)
        .filter(Speaker.profile_id == profile_id, Speaker.user_id == user_id)
        .options(selectinload(Speaker.media_file))
    )
    query = exclude_unavailable(query, include_quarantined=include_quarantined)
    tenant_pred = org_scope_pred(MediaFile.organization_id, organization_id)
    if tenant_pred is not None:
        query = query.filter(tenant_pred)
    speakers = query.all()

    # A link a voiceprint made is hidden while its FILE's voiceprints are off (issue #1280),
    # so the file is not an occurrence of the profile; the scope is the speaker's file's,
    # never the caller's argument. A person's own link is never hidden.
    view = PrivacyView(self.db)
    view.preload_files(int(s.media_file_id) for s in speakers)
    speakers = [
        s
        for s in speakers
        if s.identity_source not in MACHINE_IDENTITY_SOURCES
        or view.voiceprints(int(s.media_file_id)).enabled
    ]

    occurrences = []
    for speaker in speakers:
        media_file = speaker.media_file
        # `upload_time` is nullable: the server_default covers only an INSERT that omits
        # the column, so a backfilled or explicitly-updated row can hold NULL. Report it
        # as null rather than raising — one such row must not take out the whole
        # occurrences list for a profile.
        occurrences.append(
            {
                "media_file_id": media_file.id,
                "filename": media_file.filename,
                "title": media_file.title or media_file.filename,
                "upload_time": media_file.upload_time.isoformat()
                if media_file.upload_time
                else None,
                "speaker_label": speaker.name,
                "confidence": speaker.confidence,
                "verified": speaker.verified,
            }
        )

    # Sort by upload time (newest first). `or ""` keeps an unknown upload time at the
    # END under reverse=True; `str(None)` would sort "None" ahead of every ISO date.
    occurrences.sort(key=lambda x: str(x["upload_time"] or ""), reverse=True)

    return occurrences
