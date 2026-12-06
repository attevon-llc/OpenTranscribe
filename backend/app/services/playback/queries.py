"""The playback queries. SQL lives here, in the repository layer, never in a handler or a task.

* :func:`access_row` is the per-request re-check behind every playlist, init and segment
  request: one SELECT by ``media_file.uuid`` (unique index), filtered by the one availability
  rule, so a trashed, quarantined or deleted file stops playing before its token expires.
* :func:`store_profile` is the one writer of ``media_file.playback_profile``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.services.file_availability import available_pred


@dataclass(frozen=True)
class AccessRow:
    """What a playback request re-checks, and what a re-registration needs."""

    user_id: int
    organization_id: int | None
    storage_path: str | None


def access_row(db: Session, file_uuid: UUID | str) -> AccessRow | None:
    """The owner, tenant and original of an available file, or ``None`` when it is not."""
    row = (
        db.query(MediaFile.user_id, MediaFile.organization_id, MediaFile.storage_path)
        .filter(MediaFile.uuid == file_uuid, available_pred())
        .first()
    )
    if row is None:
        return None
    return AccessRow(
        user_id=int(row.user_id),
        organization_id=None if row.organization_id is None else int(row.organization_id),
        storage_path=str(row.storage_path) if row.storage_path else None,
    )


def store_profile(db: Session, file_id: int, profile: dict[str, Any] | None) -> None:
    """Write (or clear) a file's playback profile, the one writer of the column. Does not commit."""
    db.execute(update(MediaFile).where(MediaFile.id == file_id).values(playback_profile=profile))
