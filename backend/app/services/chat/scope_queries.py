"""SQL that resolves a chat scope (files, collections, tags) to file uuids.

``context_resolver`` decides what a scope means and owns its errors; this module runs the
statements. Every function reads only completed, available files of the caller's tenant
(:func:`_visible_files`) and returns uuids as strings. Each axis is ONE statement, whatever
the number of picks. Nothing here commits.

``organization_id`` is the caller's tenant: an id, or ``None`` for the personal workspace
(never ``UNSCOPED``: chat always runs in one tenant).
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy import Select
from sqlalchemy import select
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session

from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.services.access.permission_queries import accessible_file_ids_subquery
from app.services.files.file_availability import exclude_unavailable
from app.services.files.hidden_media_service import exclude_hidden_for


def _visible_files(db: Session, organization_id: int | None) -> Query[Any]:
    """Uuids of the completed, available files of one tenant.

    Not an access rule on its own: every caller also joins an authorized relation (an
    accessible collection, the accessible-files subquery). Unavailable (trashed or
    quarantined) files are left out for everyone, admins included: chat is a retrieval
    surface, not a review one (``context_resolver``'s module docstring).
    """
    query = db.query(MediaFile.uuid).filter(MediaFile.status == "completed")
    if organization_id is not None:
        query = query.filter(MediaFile.organization_id == organization_id)
    else:
        query = query.filter(MediaFile.organization_id.is_(None))
    return exclude_unavailable(query)


def _readable(
    user_id: int,
    organization_id: int | None,
    *,
    owned_only: bool,
    among: Select[Any] | None = None,
) -> Any:
    """The criterion "the caller may read this file": owned, or reachable by a share.

    ``among`` (the candidate file ids) keeps the readable set to those candidates.
    """
    if owned_only:
        return MediaFile.user_id == user_id
    readable = accessible_file_ids_subquery(user_id, organization_id, among=among)
    return MediaFile.id.in_(select(readable))


def explicit_file_uuids(
    db: Session,
    file_uuids: Collection[str],
    *,
    user_id: int,
    organization_id: int | None,
    owned_only: bool,
) -> set[str]:
    """The picked files the caller may read, in one statement.

    The rule ``get_file_by_uuid_with_permission`` applies to one file, without a platform
    bypass: completed, available, in the tenant, and owned or reachable through a share or an
    organization collection (``accessible_file_ids_subquery``). ``owned_only`` is that
    function's service-account rule: such an account reads only the files it owns.
    """
    if not file_uuids:
        return set()
    picked = select(MediaFile.id).where(MediaFile.uuid.in_(list(file_uuids)))
    rows = (
        _visible_files(db, organization_id)
        .filter(MediaFile.uuid.in_(list(file_uuids)))
        .filter(_readable(user_id, organization_id, owned_only=owned_only, among=picked))
        .all()
    )
    return {str(row[0]) for row in rows}


def collection_file_uuids(
    db: Session, collection_ids: Collection[int], *, organization_id: int | None
) -> set[str]:
    """The files of collections the caller was already found to see (``collection_ids``)."""
    if not collection_ids:
        return set()
    rows = (
        _visible_files(db, organization_id)
        .join(CollectionMember, CollectionMember.media_file_id == MediaFile.id)
        .filter(CollectionMember.collection_id.in_(list(collection_ids)))
        .all()
    )
    return {str(row[0]) for row in rows}


def tag_file_uuids(
    db: Session, tag_names: Collection[str], *, user_id: int, organization_id: int | None
) -> set[str]:
    """Every file the caller can read that carries one of the tags, hidden files left out.

    Tag names are unique per owner, so the name match spans every owner's tag row: a sharee's
    "atlas" reaches the owner's atlas-tagged file they were given. A tag is a wide net, not a
    pick, so the caller's hidden files stay out (issue #1102).
    """
    if not tag_names:
        return set()
    rows = exclude_hidden_for(
        _visible_files(db, organization_id)
        .join(FileTag, FileTag.media_file_id == MediaFile.id)
        .join(Tag, Tag.id == FileTag.tag_id)
        .filter(Tag.name.in_(list(tag_names)))
        .filter(_readable(user_id, organization_id, owned_only=False)),
        user_id,
    ).all()
    return {str(row[0]) for row in rows}


def accessible_file_count(db: Session, *, user_id: int, organization_id: int | None) -> int:
    """How many files "All transcripts" searches: readable, completed, available, not hidden."""
    query = exclude_hidden_for(
        _visible_files(db, organization_id).filter(
            _readable(user_id, organization_id, owned_only=False)
        ),
        user_id,
    )
    return int(query.order_by(None).count())
