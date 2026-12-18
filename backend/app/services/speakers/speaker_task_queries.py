"""The reads the speaker tasks (voiceprints, identification, attributes) make on speaker rows.

Each function takes the task's ``Session`` first and none commits. They are plain keyed reads of
one file's speakers and segments, or of a batch of profiles, so a task never loops a query per
row.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.transcript_segment import TranscriptSegment
from app.services.access.permission_service import org_scope_pred


def speaker_exists(db: Session, speaker_id: int) -> bool:
    """Whether the speaker row still exists."""
    return db.query(Speaker.id).filter(Speaker.id == speaker_id).first() is not None


def speaker_by_label(db: Session, user_id: int, media_file_id: int, label: str) -> Speaker | None:
    """The user's speaker of this file named ``label`` (``SPEAKER_00``), or ``None``."""
    return (
        db.query(Speaker)
        .filter(
            Speaker.user_id == user_id,
            Speaker.media_file_id == media_file_id,
            Speaker.name == label,
        )
        .first()
    )


def file_speaker_by_label(db: Session, file_id: int, label: str) -> Speaker | None:
    """The speaker of this file named ``label``, or ``None``."""
    return db.query(Speaker).filter(Speaker.media_file_id == file_id, Speaker.name == label).first()


def speakers_with_predicted_gender(db: Session, file_id: int) -> list[Speaker]:
    """The file's speakers that carry a gender verdict."""
    return (
        db.query(Speaker)
        .filter(Speaker.media_file_id == file_id, Speaker.predicted_gender.isnot(None))
        .all()
    )


def file_speaker_ids_ordered(db: Session, file_id: int) -> list[int]:
    """Primary keys of the file's speakers, by id: the order the batches are built in."""
    rows = db.query(Speaker.id).filter(Speaker.media_file_id == file_id).order_by(Speaker.id).all()
    return [int(row[0]) for row in rows]


def count_file_speakers(db: Session, file_id: int) -> int:
    """How many speaker rows the file has."""
    return db.query(Speaker.id).filter(Speaker.media_file_id == file_id).count()


def speaker_time_spans(db: Session, file_id: int) -> list[Any]:
    """``(speaker_id, start_time, end_time)`` of every segment of the file, in reading order."""
    return (
        db.query(
            TranscriptSegment.speaker_id,
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
        )
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.id,
        )
        .all()
    )


def segment_rows_with_speaker_names(db: Session, file_id: int) -> list[Any]:
    """``(start, end, text, speaker_id, speaker name)`` of every segment, in reading order.

    Column-only with an outer join: a per-row ``segment.speaker`` lazy load would keep
    ``transcript_segment`` under ACCESS SHARE for the whole task.
    """
    return (
        db.query(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.text,
            TranscriptSegment.speaker_id,
            Speaker.name,
        )
        .outerjoin(Speaker, Speaker.id == TranscriptSegment.speaker_id)
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.id,
        )
        .all()
    )


def segments_with_speakers(db: Session, file_id: int) -> list[TranscriptSegment]:
    """The file's segments in reading order with their speaker loaded (no lazy load per row)."""
    return (
        db.query(TranscriptSegment)
        .options(joinedload(TranscriptSegment.speaker))
        .filter(TranscriptSegment.media_file_id == file_id)
        .order_by(
            TranscriptSegment.start_time,
            TranscriptSegment.end_time,
            TranscriptSegment.id,
        )
        .all()
    )


def profiles_in_tenant(
    db: Session, user_id: int, organization_id: int | None
) -> list[SpeakerProfile]:
    """The user's profiles in one tenant (``None``: the user's personal, org-less ones)."""
    return (
        db.query(SpeakerProfile)
        .filter(
            SpeakerProfile.user_id == user_id,
            org_scope_pred(SpeakerProfile.organization_id, organization_id),
        )
        .all()
    )


def profiles_by_id(db: Session, profile_ids: Collection[int]) -> dict[int, SpeakerProfile]:
    """The profiles with these ids, keyed by id (one statement for the batch)."""
    if not profile_ids:
        return {}
    rows = db.query(SpeakerProfile).filter(SpeakerProfile.id.in_(list(profile_ids))).all()
    return {int(row.id): row for row in rows}


def speaker_ids_by_profile(db: Session, profile_ids: Collection[int]) -> dict[int, set[int]]:
    """Ids of the speakers linked to each profile (one statement for the batch)."""
    found: dict[int, set[int]] = defaultdict(set)
    if not profile_ids:
        return found
    rows = (
        db.query(Speaker.profile_id, Speaker.id)
        .filter(Speaker.profile_id.in_(list(profile_ids)))
        .all()
    )
    for profile_id, speaker_id in rows:
        found[int(profile_id)].add(int(speaker_id))
    return found


def speakers_with_profiles(db: Session, speaker_ids: Collection[int]) -> list[Speaker]:
    """The speakers with these ids, each with its profile loaded."""
    if not speaker_ids:
        return []
    return (
        db.query(Speaker)
        .options(joinedload(Speaker.profile))
        .filter(Speaker.id.in_(list(speaker_ids)))
        .all()
    )
