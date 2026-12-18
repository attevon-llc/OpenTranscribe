"""The organization-file read behind ``speaker_tenancy``'s personal-scope gate."""

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile


def organization_file_ids_of(db: Session, user_ids: Collection[int], limit: int) -> list[int]:
    """Ids of the organization files these users own, ascending, at most ``limit``."""
    rows = db.scalars(
        select(MediaFile.id)
        .where(MediaFile.user_id.in_(user_ids), MediaFile.organization_id.isnot(None))
        .order_by(MediaFile.id)
        .limit(limit)
    )
    return [int(i) for i in rows]
