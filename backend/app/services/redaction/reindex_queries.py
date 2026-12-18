"""The read of the redaction reindex sweep: the repository layer. Nothing here commits."""

from __future__ import annotations

from sqlalchemy import ColumnElement
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile


def completed_files_for_reindex(
    db: Session,
    *,
    only_stale: bool,
    model_version: str,
    limit: int | None,
    unfrozen: ColumnElement[bool],
) -> list[tuple[int, int]]:
    """``(file_id, owner_id)`` of the completed, unfrozen files to scan again, in id order.

    ``only_stale`` keeps the files scanned by another ``model_version`` (or never scanned);
    ``limit`` caps the sweep. ``unfrozen`` is the caller's legal-hold predicate. The caller dispatches after the session closes.
    """
    stmt = select(MediaFile.id, MediaFile.user_id).where(
        MediaFile.status == FileStatus.COMPLETED, unfrozen
    )
    if only_stale:
        stmt = stmt.where(
            (MediaFile.redaction_model_version != model_version)
            | (MediaFile.redaction_model_version.is_(None))
        )
    stmt = stmt.order_by(MediaFile.id)
    if limit:
        stmt = stmt.limit(limit)
    return [(int(file_id), int(owner_id)) for file_id, owner_id in db.execute(stmt).all()]
