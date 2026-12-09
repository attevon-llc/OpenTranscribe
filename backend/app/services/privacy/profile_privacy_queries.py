"""SQL the profile lifecycle needs: stale profiles and a profile's linked speakers (issue #1132).

The repository layer for the profile expiry step of the retention sweep and the profile purge
(lane L2): helpers never commit. Plans are pinned by ``tests/unit/test_privacy_rights_query_plans.py``.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import exists
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.hold_guard import held_pred

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def stale_profiles_batch(
    db: Session, cutoff: datetime, after_id: int | None, limit: int
) -> list[int]:
    """Ids of profiles nobody has used since ``cutoff``, ascending after ``after_id``.

    "Used" is ``last_interaction_at`` (v450; ``ix_speaker_profile_last_interaction_at``). A
    profile linked to a speaker of a held file is left alone: a hold freezes the file's speakers,
    and the profile is what names them (``NOT EXISTS``, an anti-join).
    """
    held_link = exists(
        select(Speaker.id)
        .join(MediaFile, MediaFile.id == Speaker.media_file_id)
        .where(Speaker.profile_id == SpeakerProfile.id, held_pred())
    )
    stmt = select(SpeakerProfile.id).where(SpeakerProfile.last_interaction_at < cutoff, ~held_link)
    if after_id is not None:
        stmt = stmt.where(SpeakerProfile.id > after_id)
    return list(db.execute(stmt.order_by(SpeakerProfile.id).limit(limit)).scalars())


def profile_ids_linked_speakers(db: Session, profile_id: int) -> list[int]:
    """Ids of the speakers linked to a profile (the speaker's ``profile_id`` index)."""
    return list(
        db.execute(
            select(Speaker.id).where(Speaker.profile_id == profile_id).order_by(Speaker.id)
        ).scalars()
    )
