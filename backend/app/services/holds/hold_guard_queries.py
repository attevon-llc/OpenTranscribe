"""The statements behind ``hold_guard``: who holds a file, and the predicates a sweep embeds.

Split from ``hold_guard`` (the vocabulary, the states and the refusals) so that the one answer to
"is this file held?" keeps its statements in the repository layer. The predicate builders
(:func:`held_pred`, :func:`not_held_pred`, :func:`held_file_ids`, :func:`unheld_file_ids`,
:func:`held_count_in`) return SQL for a caller to embed in its own statement; the three reads
take a session as their first parameter and never commit.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Iterable

from sqlalchemy import ColumnElement
from sqlalchemy import CompoundSelect
from sqlalchemy import ScalarSelect
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.content_hold import ContentHold
from app.models.content_hold import ContentHoldFile
from app.models.media import MediaFile


def _active_hold_covers_file() -> ColumnElement[bool]:
    """EXISTS an unreleased hold (any authority) covering the enclosing query's ``MediaFile``."""
    return exists().where(
        ContentHoldFile.media_file_id == MediaFile.id,
        ContentHold.id == ContentHoldFile.hold_id,
        ContentHold.released_at.is_(None),
    )


def _platform_flag() -> ColumnElement[bool]:
    """SQL predicate: the takedown's platform flag is set.

    The bare boolean, not ``IS TRUE`` (the column is NOT NULL, so they agree): the bare column
    implies the predicate ``is_quarantined OR legal_hold`` of the partial takedown review
    indexes (``app/db/list_indexes.py``), so the rare flagged rows are read from them; the
    planner cannot prove that implication from ``legal_hold IS TRUE`` and scans ``media_file``
    (PostgreSQL 17, "Partial Indexes").
    """
    return MediaFile.legal_hold.expression


def held_pred() -> ColumnElement[bool]:
    """SQL predicate: the ``MediaFile`` row is held by the platform or by an organization.

    A platform ``content_hold`` row is covered by the same EXISTS as an organization's.
    """
    return or_(_platform_flag(), _active_hold_covers_file())


def not_held_pred() -> ColumnElement[bool]:
    """SQL predicate: the ``MediaFile`` row is held by nobody. ``legal_hold`` is NOT NULL."""
    return and_(MediaFile.legal_hold.is_(False), ~_active_hold_covers_file())


def unheld_file_ids() -> Select[tuple[int]]:
    """``SELECT id`` of the files nobody holds, for ``<file column>.in_(...)`` in a write."""
    return select(MediaFile.id).where(not_held_pred())


def held_file_ids() -> CompoundSelect[tuple[int]]:
    """``SELECT id`` of the held files, for ``<file column>.in_(...)``.

    A UNION of the two authorities (platform flag, unreleased hold row) rather than
    ``select(id).where(held_pred())``: an EXISTS under an OR cannot become a join and runs as a
    per-row SubPlan, while ``col IN (UNION ...)`` is a hashed semi-join (issue #1337, G8).
    Same set as ``held_pred()``.
    """
    return (
        select(MediaFile.id)
        .where(_platform_flag())
        .union(
            select(ContentHoldFile.media_file_id)
            .join(ContentHold, ContentHold.id == ContentHoldFile.hold_id)
            .where(ContentHold.released_at.is_(None))
        )
    )


def held_count_in(scope: ColumnElement[bool]) -> ScalarSelect[int]:
    """Scalar ``count`` of the held files satisfying ``scope``, uncorrelated.

    For a facet that reports the held count beside other aggregates over the same scope: a
    semi-join through :func:`held_file_ids`, so no EXISTS runs per scoped row (#1337 G8).
    """
    return (
        select(func.count(MediaFile.id))
        .where(scope, MediaFile.id.in_(held_file_ids()))
        .correlate(None)
        .scalar_subquery()
    )


def platform_flagged_ids(db: Session, file_ids: Collection[int]) -> set[int]:
    """The files among ``file_ids`` that carry the takedown's platform flag."""
    return {
        int(row[0])
        for row in db.execute(
            select(MediaFile.id).where(MediaFile.id.in_(file_ids), MediaFile.legal_hold.is_(True))
        )
    }


def active_hold_rows(db: Session, file_ids: Collection[int]) -> list[tuple[int, str, str]]:
    """``(file id, hold uuid, authority)`` of every unreleased hold covering ``file_ids``, oldest first."""
    return [
        (int(file_id), str(hold_uuid), str(authority))
        for file_id, hold_uuid, authority in db.execute(
            select(ContentHoldFile.media_file_id, ContentHold.uuid, ContentHold.authority)
            .join(ContentHold, ContentHold.id == ContentHoldFile.hold_id)
            .where(ContentHoldFile.media_file_id.in_(file_ids), ContentHold.released_at.is_(None))
            .order_by(ContentHold.id)
        )
    ]


def file_statuses(db: Session, file_ids: Iterable[int]) -> dict[int, object]:
    """The processing status of each named file."""
    return {
        int(file_id): status
        for file_id, status in db.execute(
            select(MediaFile.id, MediaFile.status).where(MediaFile.id.in_(file_ids))
        )
    }
