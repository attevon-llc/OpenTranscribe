"""The reads and the one write ``split_shared_storage_paths`` makes (no commits)."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.services.privacy.purge_file_guard import protected_file_pred
from app.services.privacy.purge_file_guard import unprotected_file_pred


def protected_ids(db: Session, file_ids: list[int]) -> set[int]:
    """The held or quarantined files among ``file_ids`` (``purge_file_guard``)."""
    if not file_ids:
        return set()
    rows = db.query(MediaFile.id).filter(MediaFile.id.in_(file_ids), protected_file_pred())
    return {int(r[0]) for r in rows}


def filename_and_owner(db: Session, file_id: int) -> tuple[str | None, int]:
    """The file's name and owner id; raises ``NoResultFound`` when the row is gone."""
    row = db.query(MediaFile.filename, MediaFile.user_id).filter(MediaFile.id == file_id).one()
    return row[0], int(row[1])


def repoint_unprotected(db: Session, file_id: int, new_key: str) -> int:
    """Point the file at ``new_key`` and clear its playback copy; returns the rows changed.

    A file that is now held or quarantined is left as it stands, so the result is 0 or 1.
    """
    return int(
        db.query(MediaFile)
        .filter(MediaFile.id == file_id, unprotected_file_pred())
        .update({"storage_path": new_key, "playback_path": None}, synchronize_session=False)
    )
