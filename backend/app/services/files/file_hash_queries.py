"""Statements behind duplicate detection by content fingerprint (``file_hash``).

Every function takes the caller's ``Session`` first; none commits. "A file that already
exists" has one definition here, :func:`_only_live_files`.
"""

from __future__ import annotations

from sqlalchemy import and_
from sqlalchemy import or_
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.enums import FileStatus
from app.core.tenancy import OrgScope
from app.core.tenancy import _Unscoped
from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.services.files.file_availability import available_pred
from app.utils.db_helpers import org_stamp_is

_FAILED_STATUSES = [FileStatus.ERROR, FileStatus.CANCELLED, FileStatus.ORPHANED]


def _only_live_files(query: Query[MediaFile]) -> Query[MediaFile]:
    """Restrict a ``MediaFile`` query to rows a duplicate may legitimately point at.

    Excludes failed/cancelled/orphaned rows, PENDING rows with no ``storage_path`` (uploads
    that never completed) and trashed rows (issue #1101: a re-upload of a file in the trash
    creates a new file), so neither a previous failure nor a delete can block a re-upload of
    the same content. A quarantined row still counts.
    """
    query = query.filter(
        MediaFile.status.notin_(_FAILED_STATUSES),
        available_pred(include_quarantined=True),
    )
    return query.filter(
        or_(
            MediaFile.status != FileStatus.PENDING,
            and_(
                MediaFile.status == FileStatus.PENDING,
                MediaFile.storage_path.isnot(None),
                MediaFile.storage_path != "",
            ),
        )
    )


def user_has_organization_membership(db: Session, user_id: int) -> bool:
    """Whether the user belongs to any organization."""
    return (
        db.query(OrganizationMembership.id)
        .filter(OrganizationMembership.user_id == user_id)
        .first()
        is not None
    )


def live_file_by_fingerprint(
    db: Session, fingerprint: str, user_id: int | None, organization_id: OrgScope
) -> MediaFile | None:
    """A live file whose ``file_hash`` or ``imohash`` equals ``fingerprint``.

    ``user_id`` narrows to one owner; an organization scope other than ``UNSCOPED`` narrows to
    that tenant's stamp.
    """
    query = db.query(MediaFile).filter(
        or_(MediaFile.file_hash == fingerprint, MediaFile.imohash == fingerprint)
    )
    if user_id is not None:
        query = query.filter(MediaFile.user_id == user_id)
    if not isinstance(organization_id, _Unscoped):
        query = query.filter(org_stamp_is(MediaFile.organization_id, organization_id))
    return _only_live_files(query).first()


def live_file_by_imohash(
    db: Session,
    imohash: str,
    exclude_file_id: int | None,
    tenant: ColumnElement[bool] | None,
) -> MediaFile | None:
    """A live file with this server-computed ``imohash``, optionally outside ``exclude_file_id``.

    ``tenant`` is a ready SQL predicate over ``MediaFile`` (see
    ``file_hash.import_tenant_predicate``) or None for no tenant gate.
    """
    query = db.query(MediaFile).filter(MediaFile.imohash == imohash)
    if exclude_file_id is not None:
        query = query.filter(MediaFile.id != exclude_file_id)
    if tenant is not None:
        query = query.filter(tenant)
    return _only_live_files(query).first()


def failed_duplicates(
    db: Session, fingerprint: str, user_id: int, organization_id: OrgScope
) -> list[MediaFile]:
    """The user's failed or never-completed files carrying ``fingerprint``."""
    query = db.query(MediaFile)
    if not isinstance(organization_id, _Unscoped):
        query = query.filter(org_stamp_is(MediaFile.organization_id, organization_id))
    return query.filter(
        or_(MediaFile.file_hash == fingerprint, MediaFile.imohash == fingerprint),
        MediaFile.user_id == user_id,
        or_(
            MediaFile.status.in_(_FAILED_STATUSES),
            # no storage_path means the upload never completed
            and_(
                MediaFile.status == FileStatus.PENDING,
                or_(MediaFile.storage_path.is_(None), MediaFile.storage_path == ""),
            ),
        ),
    ).all()
