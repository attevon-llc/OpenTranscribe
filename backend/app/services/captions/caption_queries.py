"""Reads behind the caption and subtitle surfaces: segments, speakers and file flags.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.media import TranscriptSegment
from app.models.speaker import Speaker
from app.services.files.file_availability import available_pred


def speaker_label_rows(db: Session, speaker_ids: Collection[int]) -> list[Any]:
    """The columns ``canonical_speaker_label_for_row`` reads, for ``speaker_ids``."""
    return list(
        db.execute(
            select(
                Speaker.id,
                Speaker.name,
                Speaker.display_name,
                Speaker.suggested_name,
                Speaker.confidence,
                Speaker.suggestion_source,
                Speaker.verified,
                Speaker.identity_source,
                Speaker.media_file_id,
            ).where(Speaker.id.in_(speaker_ids))
        ).all()
    )


def segments_in_time_order(db: Session, media_file_id: int) -> list[TranscriptSegment]:
    """Every segment of one file in time order, ties broken by id."""
    return list(
        db.scalars(
            select(TranscriptSegment)
            .where(TranscriptSegment.media_file_id == media_file_id)
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        ).all()
    )


def media_file_exists(db: Session, media_file_id: int) -> bool:
    """Whether a file row with this id exists."""
    return bool(db.scalar(select(exists().where(MediaFile.id == media_file_id))))


def get_media_file(db: Session, media_file_id: int) -> MediaFile | None:
    """The file row, or ``None``."""
    return db.get(MediaFile, media_file_id)


def redaction_status_by_id(db: Session, file_ids: Collection[int]) -> dict[int, Any]:
    """``{file id: redaction_status}`` for the files that exist."""
    rows = db.execute(
        select(MediaFile.id, MediaFile.redaction_status).where(MediaFile.id.in_(file_ids))
    ).all()
    return {int(fid): status for fid, status in rows}


def redaction_state_of_file(db: Session, file_id: int) -> Any | None:
    """``(redaction_status, organization_id)`` of one file, or ``None``."""
    return db.execute(
        select(MediaFile.redaction_status, MediaFile.organization_id).where(MediaFile.id == file_id)
    ).first()


def organization_id_of_file(db: Session, file_id: int) -> int | None:
    """The tenant stamp of one file (``None`` for a personal file or a missing one)."""
    return db.scalar(select(MediaFile.organization_id).where(MediaFile.id == file_id))


def available_file_ids(
    db: Session, file_ids: Collection[int], *, include_quarantined: bool
) -> set[int]:
    """Which of ``file_ids`` are neither trashed nor (unless exempt) quarantined."""
    return {
        int(fid)
        for fid in db.scalars(
            select(MediaFile.id).where(
                MediaFile.id.in_(file_ids),
                available_pred(include_quarantined=include_quarantined),
            )
        ).all()
    }
