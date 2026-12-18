"""The reads and the one write the demo seed makes on the files it injects (no commits)."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.core.redaction_defaults import REDACTION_STATUS_PENDING
from app.models.media import MediaFile
from app.models.speaker import Speaker


def speakers_named(db: Session, media_file_id: int, names: Collection[str]) -> list[Speaker]:
    """The file's speakers whose label is one of ``names``."""
    return list(
        db.query(Speaker).filter(Speaker.media_file_id == media_file_id, Speaker.name.in_(names))
    )


def get_media_file(db: Session, media_file_id: int) -> MediaFile | None:
    """The file with this id, or ``None``."""
    return db.get(MediaFile, media_file_id)


def set_upload_facts(
    db: Session, media_file_id: int, *, filename: str, content_type: str, file_size: int
) -> None:
    """Record what the uploaded media turned out to be on the injected row."""
    db.query(MediaFile).filter(MediaFile.id == media_file_id).update(
        {"filename": filename, "content_type": content_type, "file_size": file_size}
    )


def media_id_by_uuid(db: Session, file_uuid: str) -> int | None:
    """The id of the file with this uuid, or ``None``."""
    found: int | None = db.query(MediaFile.id).filter(MediaFile.uuid == file_uuid).scalar()
    return found


def count_pending_redactions(db: Session) -> int:
    """How many files still wait for their redaction scan."""
    return int(
        db.query(MediaFile).filter(MediaFile.redaction_status == REDACTION_STATUS_PENDING).count()
    )


def count_user_files(db: Session, user_id: int) -> int:
    """How many files the user owns."""
    return int(db.query(MediaFile).filter(MediaFile.user_id == user_id).count())
