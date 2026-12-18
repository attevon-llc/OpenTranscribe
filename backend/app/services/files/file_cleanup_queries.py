"""The reads ``purge_media_file`` runs before it destroys a file.

Functions take the caller's session and never commit. The row lock taken here lasts until the
caller's next commit or rollback.
"""

from sqlalchemy import ColumnElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker


def lock_file_row(db: Session, file_id: int) -> bool:
    """Row-lock the file ``FOR UPDATE``; False when it no longer exists."""
    row = db.execute(
        select(MediaFile.id).where(MediaFile.id == file_id).with_for_update(of=MediaFile)
    ).first()
    return row is not None


def file_is_eligible(db: Session, file_id: int, eligible: ColumnElement[bool]) -> bool:
    """Whether the file still satisfies the caller's ``eligible`` predicate."""
    return (
        db.execute(select(MediaFile.id).where(MediaFile.id == file_id, eligible)).first()
        is not None
    )


def speaker_ids_of_file(db: Session, file_id: int) -> list[int]:
    """Ids of the file's speakers, read before the row delete cascades them away."""
    return [int(i) for i in db.scalars(select(Speaker.id).where(Speaker.media_file_id == file_id))]
