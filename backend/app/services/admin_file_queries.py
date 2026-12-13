"""Media-file reads for the admin quarantine, retention and file-picker routes. None commit."""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import and_
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased

from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.user import User


def takedown_review_pred(*, include_legal_holds: bool) -> ColumnElement[bool]:
    """Taken-down files, and legal-held ones with ``include_legal_holds``.

    The bare booleans, not ``IS TRUE``: ``is_quarantined OR legal_hold`` is word for word the
    predicate of the partial review indexes (``app/db/list_indexes.py``), and ``is_quarantined``
    alone implies it, so the planner can prove either form satisfies the index (PostgreSQL 17,
    "Partial Indexes": the WHERE clause must imply the index predicate).
    """
    if include_legal_holds:
        return or_(MediaFile.is_quarantined, MediaFile.legal_hold)
    return MediaFile.is_quarantined.expression


#: The review queue's order: newest takedown first, files held without one (``quarantined_at``
#: NULL) after them, ``id`` as the tie-break. ``ix_media_file_takedown_review`` is built in
#: exactly this order, so a page is a seek in it.
TAKEDOWN_REVIEW_KEYSET = Keyset(
    [MediaFile.quarantined_at, MediaFile.id], ["desc", "desc"], ["last", None]
)


def takedown_review_keys(row: Any) -> tuple[Any, ...]:
    """The review order's key values of a ``(MediaFile, ...)`` result row."""
    return TAKEDOWN_REVIEW_KEYSET.values_of(row[0])


def list_quarantined_files(
    db: Session, *, include_legal_holds: bool, cursor: str | None, limit: int
) -> tuple[list[Any], str | None]:
    """A keyset page of quarantined (and optionally held) files with owner context.

    Each row is ``(MediaFile, owner, quarantined_by, Organization)`` in
    :data:`TAKEDOWN_REVIEW_KEYSET` order, with the cursor after the page (``None`` on the last).
    A takedown filed while an administrator pages never shifts the next page.

    Raises:
        InvalidCursorError: ``cursor`` is not a review-queue cursor (the API answers 422).
    """
    owner_alias = aliased(User)
    quarantined_by_alias = aliased(User)
    stmt = (
        select(MediaFile, owner_alias, quarantined_by_alias, Organization)
        .where(takedown_review_pred(include_legal_holds=include_legal_holds))
        .outerjoin(owner_alias, owner_alias.id == MediaFile.user_id)
        .outerjoin(quarantined_by_alias, quarantined_by_alias.id == MediaFile.quarantined_by)
        .outerjoin(Organization, Organization.id == MediaFile.organization_id)
    )
    stmt = after(stmt, TAKEDOWN_REVIEW_KEYSET, TAKEDOWN_REVIEW_KEYSET.parse(cursor))
    rows = db.execute(stmt.order_by(*TAKEDOWN_REVIEW_KEYSET.order_by()).limit(limit + 1)).all()
    return split_page(rows, limit, TAKEDOWN_REVIEW_KEYSET, values=takedown_review_keys)


#: The rows a retention preview lists; its count and size cover every eligible file.
RETENTION_PREVIEW_ROWS = 100


def retention_eligible_pred(
    retention_days: int, delete_error_files: bool, guard: ColumnElement[bool]
) -> ColumnElement[bool]:
    """The files a retention run would delete.

    ``guard`` is the sweep's own never-take predicate (``tasks.cleanup.retention_guard_pred``),
    passed in by the caller because services do not import tasks.
    """
    cutoff = datetime.now(UTC) - timedelta(days=retention_days)
    eligible_statuses = [FileStatus.COMPLETED]
    if delete_error_files:
        eligible_statuses.append(FileStatus.ERROR)
    return and_(
        or_(
            and_(MediaFile.completed_at.isnot(None), MediaFile.completed_at < cutoff),
            and_(MediaFile.completed_at.is_(None), MediaFile.upload_time < cutoff),
        ),
        MediaFile.status.in_([s.value for s in eligible_statuses]),
        guard,
    )


def retention_eligible_summary(
    db: Session, eligible: ColumnElement[bool]
) -> tuple[int, int, list[int]]:
    """``(files, total bytes, organization ids)`` over every file ``eligible`` selects.

    One aggregate statement: the preview used to load every eligible file with its speakers to
    count them and sum their sizes, tens of thousands of rows on a large library.
    """
    row = (
        db.query(
            func.count(),
            func.coalesce(func.sum(MediaFile.file_size), 0),
            func.array_agg(func.distinct(MediaFile.organization_id)),
        )
        .filter(eligible)
        .one()
    )
    return int(row[0]), int(row[1]), [int(o) for o in (row[2] or []) if o is not None]


def retention_eligible_sample(db: Session, eligible: ColumnElement[bool], limit: int) -> list[Any]:
    """The oldest ``limit`` eligible files, the columns the preview shows, oldest upload first."""
    return list(
        db.query(
            MediaFile.uuid,
            MediaFile.filename,
            MediaFile.user_id,
            MediaFile.completed_at,
            MediaFile.upload_time,
            MediaFile.file_size,
            MediaFile.status,
        )
        .filter(eligible)
        .order_by(MediaFile.upload_time, MediaFile.id)
        .limit(limit)
        .all()
    )


#: The pickers' order: newest upload first, ``id`` as the tie-break. ``upload_time`` only has a
#: server default, so its NULLs sort first, PostgreSQL's default for DESC.
ADMIN_FILE_MATCH_KEYSET = Keyset(
    [MediaFile.upload_time, MediaFile.id], ["desc", "desc"], ["first", None]
)


def admin_file_match_rows(
    db: Session, where: list[ColumnElement[bool]], *, cursor: str | None, limit: int
) -> tuple[list[Any], str | None]:
    """A keyset page of ``(file, owner, organization)`` rows satisfying ``where``, newest first.

    Raises:
        InvalidCursorError: ``cursor`` is not a file-picker cursor (the API answers 422).
    """
    stmt = (
        select(MediaFile, User, Organization)
        .outerjoin(User, User.id == MediaFile.user_id)
        .outerjoin(Organization, Organization.id == MediaFile.organization_id)
        .where(*where)
    )
    stmt = after(stmt, ADMIN_FILE_MATCH_KEYSET, ADMIN_FILE_MATCH_KEYSET.parse(cursor))
    rows = db.execute(stmt.order_by(*ADMIN_FILE_MATCH_KEYSET.order_by()).limit(limit + 1)).all()
    return split_page(
        rows,
        limit,
        ADMIN_FILE_MATCH_KEYSET,
        values=lambda r: ADMIN_FILE_MATCH_KEYSET.values_of(r[0]),
    )
