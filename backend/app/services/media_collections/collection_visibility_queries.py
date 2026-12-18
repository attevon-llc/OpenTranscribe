"""Statements behind ``collection_visibility`` that the shared access queries do not hold.

Every function takes the caller's ``Session`` first; none commits.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile


def collections_on_files_in_own_tenant(
    db: Session, file_ids: Sequence[int], user_id: int
) -> list[tuple[int, Collection]]:
    """``(file_id, collection)`` for the caller's own collections in each file's own tenant.

    One statement for files of any number of tenants: the tenant of a file is its
    ``organization_id`` column, matched against the collection's (an organization file reads
    the organization's collections, a personal file the caller's personal ones), by name
    then id.
    """
    rows = db.execute(
        select(CollectionMember.media_file_id, Collection)
        .join(Collection, Collection.id == CollectionMember.collection_id)
        .join(MediaFile, MediaFile.id == CollectionMember.media_file_id)
        .where(
            CollectionMember.media_file_id.in_(file_ids),
            or_(
                and_(
                    MediaFile.organization_id.is_not(None),
                    Collection.organization_id == MediaFile.organization_id,
                ),
                and_(
                    MediaFile.organization_id.is_(None),
                    Collection.user_id == user_id,
                    Collection.organization_id.is_(None),
                ),
            ),
        )
        .order_by(Collection.name, Collection.id)
    )
    return [(int(fid), collection) for fid, collection in rows]
