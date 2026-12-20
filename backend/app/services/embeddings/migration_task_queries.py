"""The statements of the speaker embedding and attribute migration tasks: the repository layer.

Every function takes the task's ``Session`` first and none commits. They are batch (maintenance)
reads and one set-based UPDATE; the per-file reads are keyed by ``media_file_id``.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import Select
from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker


def speakers_of_file(db: Session, file_id: int) -> list[Speaker]:
    """Every speaker row of the file."""
    return list(db.execute(select(Speaker).where(Speaker.media_file_id == file_id)).scalars().all())


def completed_files_with_unpredicted_speakers(db: Session) -> list[MediaFile]:
    """Completed files with a speaker whose attributes were never predicted."""
    return list(
        db.execute(
            select(MediaFile).where(
                MediaFile.status == FileStatus.COMPLETED,
                exists().where(
                    (Speaker.media_file_id == MediaFile.id)
                    & (Speaker.attributes_predicted_at.is_(None))
                ),
            )
        )
        .scalars()
        .all()
    )


def completed_files_with_speakers(db: Session) -> list[MediaFile]:
    """Every completed file that has at least one speaker."""
    return list(
        db.execute(
            select(MediaFile).where(
                MediaFile.status == FileStatus.COMPLETED,
                exists().where(Speaker.media_file_id == MediaFile.id),
            )
        )
        .scalars()
        .all()
    )


def reset_predicted_attributes(
    db: Session, unheld_file_ids: Select[tuple[int]], exclude_file_ids: Collection[int]
) -> int:
    """Clear the predicted attributes of the speakers on ``unheld_file_ids``; returns the count.

    ``unheld_file_ids`` is the caller's legal-hold selection (a held file's speakers keep what
    they hold); the speakers of ``exclude_file_ids`` keep it too. Not committed.
    """
    stmt = update(Speaker).where(
        Speaker.attributes_predicted_at.isnot(None),
        Speaker.media_file_id.in_(unheld_file_ids),
    )
    if exclude_file_ids:
        stmt = stmt.where(Speaker.media_file_id.notin_(list(exclude_file_ids)))
    result = db.execute(
        stmt.values(
            attributes_predicted_at=None,
            predicted_gender=None,
            predicted_age_range=None,
            attribute_confidence=None,
        ).execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)
