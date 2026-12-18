"""The reads ``batch_speaker_matching`` makes: which speakers it may match, and its tally."""

from __future__ import annotations

from sqlalchemy import ColumnElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerMatch
from app.services.privacy.purge_file_guard import unprotected_file_pred


def _on_unprotected_file() -> ColumnElement[bool]:
    """``Speaker`` of a file neither held nor quarantined (``purge_file_guard``)."""
    return Speaker.media_file_id.in_(select(MediaFile.id).where(unprotected_file_pred()))


def speakers_to_match(db: Session) -> tuple[list[Speaker], int]:
    """The speakers this run may match, and how many it leaves out because their file is frozen.

    A legal hold or a quarantine freezes a file's speakers as they stand (``hold_guard``): no match
    record or name suggestion is written for them.
    """
    on_unprotected = _on_unprotected_file()
    skipped = int(db.query(Speaker).filter(~on_unprotected).count())
    return db.query(Speaker).filter(on_unprotected).all(), skipped


def still_unprotected(db: Session, speaker: Speaker) -> bool:
    """Whether the speaker's file is still neither held nor quarantined (a hold can land mid-run)."""
    return bool(
        db.query(Speaker.id).filter(Speaker.id == speaker.id, _on_unprotected_file()).first()
    )


def count_speaker_matches(db: Session) -> int:
    """How many speaker match records exist."""
    return int(db.query(SpeakerMatch).count())
