"""Reads behind carrying a file's speaker corrections across a re-run.

Functions take a ``Session`` and plain arguments and never commit.
"""

from collections.abc import Collection

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.speaker import Speaker
from app.models.speaker import SpeakerCannotLink
from app.models.speaker import SpeakerCorrectionCarryover
from app.models.speaker import SpeakerProfileBlacklist
from app.models.transcript_segment import TranscriptSegment


def segment_spans(db: Session, media_file_id: int) -> list[tuple[int, float, float]]:
    """``(speaker id, start, end)`` of every attributed segment of a file."""
    rows = (
        db.query(
            TranscriptSegment.speaker_id, TranscriptSegment.start_time, TranscriptSegment.end_time
        )
        .filter(
            TranscriptSegment.media_file_id == media_file_id,
            TranscriptSegment.speaker_id.isnot(None),
        )
        .all()
    )
    return [(int(sid), float(start), float(end)) for sid, start, end in rows if sid is not None]


def file_speaker_ids(db: Session, media_file_id: int) -> set[int]:
    """The ids of the speakers of one file."""
    return {int(r[0]) for r in db.query(Speaker.id).filter(Speaker.media_file_id == media_file_id)}


def blacklist_rows(db: Session, speaker_ids: Collection[int]) -> list[tuple[int, int, str | None]]:
    """``(speaker id, profile id, reason)`` of these speakers' profile blacklist rows."""
    rows = (
        db.query(
            SpeakerProfileBlacklist.speaker_id,
            SpeakerProfileBlacklist.profile_id,
            SpeakerProfileBlacklist.reason,
        )
        .filter(SpeakerProfileBlacklist.speaker_id.in_(list(speaker_ids)))
        .all()
    )
    return [(int(sid), int(pid), reason) for sid, pid, reason in rows]


def cannot_link_rows(
    db: Session, speaker_ids: Collection[int]
) -> list[tuple[int, int, str | None]]:
    """``(speaker, partner, reason)`` of every cannot-link pair that names one of these speakers."""
    ids = list(speaker_ids)
    rows = (
        db.query(
            SpeakerCannotLink.speaker_id,
            SpeakerCannotLink.cannot_link_speaker_id,
            SpeakerCannotLink.reason,
        )
        .filter(
            or_(
                SpeakerCannotLink.speaker_id.in_(ids),
                SpeakerCannotLink.cannot_link_speaker_id.in_(ids),
            )
        )
        .all()
    )
    return [(int(a), int(b), reason) for a, b, reason in rows]


def carryover_rows(db: Session, media_file_id: int) -> list[SpeakerCorrectionCarryover]:
    """The corrections stashed for one file."""
    return (
        db.query(SpeakerCorrectionCarryover)
        .filter(SpeakerCorrectionCarryover.media_file_id == media_file_id)
        .all()
    )
