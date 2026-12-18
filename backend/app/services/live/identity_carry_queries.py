"""SQL of :mod:`app.services.live.identity_carry`: the draft's speakers and the profiles they name."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session


def file_is_live(db: Session, media_file_id: int) -> bool:
    """Whether the file is a live recording (``False`` for a missing file)."""
    return bool(
        db.execute(select(MediaFile.live).where(MediaFile.id == media_file_id)).scalar_one_or_none()
    )


def speakers_by_ids(db: Session, speaker_ids: Sequence[int]) -> list[Speaker]:
    """The speaker rows with these ids, one statement."""
    return list(db.execute(select(Speaker).where(Speaker.id.in_(speaker_ids))).scalars())


def get_speaker(db: Session, speaker_id: int) -> Speaker | None:
    """One speaker row by primary key."""
    return db.get(Speaker, speaker_id)


def profile_exists(db: Session, profile_id: int) -> bool:
    """Whether the speaker profile still exists."""
    return (
        db.execute(
            select(SpeakerProfile.id).where(SpeakerProfile.id == profile_id)
        ).scalar_one_or_none()
        is not None
    )


def delete_speakers(db: Session, speaker_ids: Sequence[int]) -> None:
    """Delete these speaker rows (the caller flushes and commits)."""
    db.execute(delete(Speaker).where(Speaker.id.in_(speaker_ids)))
