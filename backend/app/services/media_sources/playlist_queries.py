"""Statements behind playlist import: duplicate detection of already-imported videos.

Every function takes the caller's ``Session`` first; none commits.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.utils.db_helpers import org_stamp_is


def find_by_youtube_id(
    db: Session, user_id: int, organization_id: int | None, youtube_id: str
) -> MediaFile | None:
    """The user's file in this tenant whose ``metadata_raw`` names ``youtube_id``, or None."""
    return (
        db.query(MediaFile)
        .filter(
            MediaFile.user_id == user_id,
            org_stamp_is(MediaFile.organization_id, organization_id),
            text("metadata_raw->>'youtube_id' = :youtube_id"),
        )
        .params(youtube_id=youtube_id)
        .first()
    )
