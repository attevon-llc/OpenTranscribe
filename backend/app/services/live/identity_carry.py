"""Carry what a person confirmed on a live draft over to the batch transcript (issue #69).

The live draft names its speakers ``SPEAKER_00``, ``SPEAKER_01``... in the engine's own
numbering, and the user may confirm who one of them is while the batch pass runs (the view
renames the draft's row through ``PUT /speakers/{uuid}``). The batch pass then replaces the
segments, and ``create_or_get_speaker`` hands it the draft's rows BY LABEL: its ``SPEAKER_00`` is
a different voice from the draft's, so a name left on the row would silently label the wrong
person.

So the identities are carried by the audio, the rule ``speaker_correction_carryover`` states for
corrections: what the person judged was a voice, and a voice is its time spans.

1. :func:`stash_live_draft`, just before the batch save replaces the draft's segments, reads each
   draft speaker's spans and, for those a PERSON confirmed (``is_person_verified`` with a name or
   a profile link), the identity.
2. :func:`carry_confirmed_identities`, just after the new segments are in (same transaction),
   gives each confirmed identity to the one batch speaker that spoke mostly inside its spans
   (:data:`INHERIT_SHARE` of the batch speaker's own speech, the most overlap winning, one
   identity per speaker and one speaker per identity). A draft row that is not the home of its
   own identity is cleared first, and a draft row left with no speech is deleted.

Nothing the engine only suggested is read: an unconfirmed live suggestion is not on the draft's
rows at all (``save_draft`` writes none), and a speaker that is not ``is_person_verified`` is not
stashed. An identity whose profile was deleted has no ``profile_id`` left to carry (the foreign
key is ``SET NULL``), so a deleted profile does not come back.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import delete
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.speakers.speaker_correction_carryover import Spans
from app.services.speakers.speaker_correction_carryover import spans_by_speaker
from app.services.speakers.speaker_correction_carryover import spans_length
from app.services.speakers.speaker_correction_carryover import spans_overlap
from app.services.speakers.speaker_profile_activity import touch_profile_interaction
from app.utils.speaker_identity_detail import ORIGIN_CONFIRMED
from app.utils.speaker_identity_source import after_name_cleared
from app.utils.speaker_identity_source import is_person_verified
from app.utils.speaker_identity_source import record_human_identity
from app.utils.speaker_name_rules import is_assigned_speaker_name

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: A batch speaker inherits an identity when at least this share of its own speech lies inside
#: the confirmed draft speaker's spans (the value ``speaker_correction_carryover`` uses).
INHERIT_SHARE = 0.5


@dataclass(frozen=True)
class ConfirmedIdentity:
    """What a person confirmed for one draft speaker, and the audio they judged it by."""

    speaker_id: int
    display_name: str | None
    profile_id: int | None
    user_id: int | None
    spans: Spans


@dataclass(frozen=True)
class DraftState:
    """The draft's speakers just before the batch result replaces it."""

    speaker_ids: frozenset[int]
    confirmed: tuple[ConfirmedIdentity, ...]


def stash_live_draft(db: Session, media_file_id: int) -> DraftState | None:
    """Read the live draft before its segments are replaced; ``None`` for any other file.

    Call it while the draft's segments and speaker rows still exist. Only a file that is a live
    recording and already holds segments (the draft) has anything to carry.
    """
    is_live = db.execute(
        select(MediaFile.live).where(MediaFile.id == media_file_id)
    ).scalar_one_or_none()
    if not is_live:
        return None
    spans = spans_by_speaker(db, media_file_id)
    if not spans:
        return None
    confirmed = tuple(
        ConfirmedIdentity(
            speaker_id=int(speaker.id),
            display_name=str(speaker.display_name)
            if is_assigned_speaker_name(speaker.display_name)
            else None,
            profile_id=int(speaker.profile_id) if speaker.profile_id is not None else None,
            user_id=int(speaker.identity_source_user_id)
            if speaker.identity_source_user_id is not None
            else None,
            spans=spans[int(speaker.id)],
        )
        for speaker in db.execute(select(Speaker).where(Speaker.id.in_(sorted(spans)))).scalars()
        if is_person_verified(speaker)
        and (is_assigned_speaker_name(speaker.display_name) or speaker.profile_id is not None)
    )
    return DraftState(frozenset(spans), confirmed)


def _assign(confirmed: tuple[ConfirmedIdentity, ...], new: dict[int, Spans]) -> dict[int, int]:
    """``batch speaker id -> index of the identity it inherits``, one each, most overlap first."""
    pairs: list[tuple[float, int, int]] = []
    for index, identity in enumerate(confirmed):
        for speaker_id, own in new.items():
            speech = spans_length(own)
            overlap = spans_overlap(own, identity.spans)
            if speech > 0 and overlap >= INHERIT_SHARE * speech:
                pairs.append((overlap, index, speaker_id))
    taken_identities: set[int] = set()
    assigned: dict[int, int] = {}
    for _overlap, index, speaker_id in sorted(pairs, reverse=True):
        if index in taken_identities or speaker_id in assigned:
            continue
        taken_identities.add(index)
        assigned[speaker_id] = index
    return assigned


def carry_confirmed_identities(db: Session, media_file_id: int, draft: DraftState) -> int:
    """Give each confirmed identity to the batch speaker that spoke where it did.

    Adds to the session; the caller commits with the segment save.

    Returns:
        The number of identities carried.
    """
    new = spans_by_speaker(db, media_file_id)
    assigned = _assign(draft.confirmed, new)
    homes = {draft.confirmed[index].speaker_id: sid for sid, index in assigned.items()}
    for identity in draft.confirmed:
        if homes.get(identity.speaker_id) != identity.speaker_id:
            _clear(db, identity.speaker_id)
    for speaker_id, index in assigned.items():
        if draft.confirmed[index].speaker_id != speaker_id:
            _give(db, speaker_id, draft.confirmed[index])
    orphans = sorted(draft.speaker_ids - set(new))
    if orphans:
        db.execute(delete(Speaker).where(Speaker.id.in_(orphans)))
    db.flush()
    logger.info(
        "Carried %d of %d confirmed live identities to the batch transcript of file %s",
        len(assigned),
        len(draft.confirmed),
        media_file_id,
    )
    return len(assigned)


def _clear(db: Session, speaker_id: int) -> None:
    """Take a name the draft's numbering gave this row off it (the batch's row is another voice)."""
    speaker = db.get(Speaker, speaker_id)
    if speaker is None:
        return
    speaker.display_name = None
    speaker.profile_id = None
    speaker.verified = False
    after_name_cleared(speaker, user_id=None)


def _give(db: Session, speaker_id: int, identity: ConfirmedIdentity) -> None:
    speaker = db.get(Speaker, speaker_id)
    if speaker is None:
        return
    still_there = identity.profile_id is not None and (
        db.execute(
            select(SpeakerProfile.id).where(SpeakerProfile.id == identity.profile_id)
        ).scalar_one_or_none()
        is not None
    )
    speaker.display_name = identity.display_name
    speaker.profile_id = identity.profile_id if still_there else None
    speaker.verified = True
    # The person's confirmation lives on as this link: the voiceprint is still in use.
    touch_profile_interaction(db, speaker.profile_id, "human_link")
    record_human_identity(speaker, user_id=identity.user_id, origin=ORIGIN_CONFIRMED)
