"""The demo account's per-file licence rows. Does not commit."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.core.demo_info import DEMO_LICENSE_KEY
from app.models.media import MediaFile


def demo_licence_rows(db: Session, user_id: int) -> list[Any]:
    """``(uuid, metadata_important)`` of every file the user owns that carries a licence record."""
    rows: list[Any] = (
        db.query(MediaFile.uuid, MediaFile.metadata_important)
        .filter(
            MediaFile.user_id == user_id,
            MediaFile.metadata_important[DEMO_LICENSE_KEY].isnot(None),
        )
        .all()
    )
    return rows
