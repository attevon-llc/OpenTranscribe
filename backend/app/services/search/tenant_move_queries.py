"""Repository layer of a tenant move (#978 SM-C). All of its SQL.

Reads of ``media_file`` that scope a move to one tenant, the move's rows of ``search_index_run``,
and the writes of ``search_tenant_space`` / ``search_embedding_space`` a move needs beyond
``space_queries`` (pin the organizations that follow the personal row, clear a pending space).
Each function takes the caller's session and never commits; every query names the index it uses
(``tests/unit/search/test_tenant_move_query_plans.py`` reads the plans). The run RECORD itself (insert,
state changes) stays in ``rebuild_run_queries``: the run table is shared.

A tenant is ``organization_id`` (``None`` = the personal scope, ``media_file.organization_id IS
NULL``), the same tenant ``space_routing`` routes by.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any
from typing import NamedTuple
from typing import cast

from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import tuple_
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.search_embedding_space import SearchEmbeddingSpace
from app.models.search_embedding_space import SearchTenantSpace
from app.models.search_index_run import OPEN_MOVE_SQL
from app.models.search_index_run import SWAPPED_MOVE_SQL
from app.models.search_index_run import SearchIndexRun


def _files_of(organization_id: int | None) -> ColumnElement[bool]:
    return (
        MediaFile.organization_id == organization_id
        if organization_id is not None
        else MediaFile.organization_id.is_(None)
    )


def _runs_of(organization_id: int | None) -> ColumnElement[bool]:
    return (
        SearchIndexRun.organization_id == organization_id
        if organization_id is not None
        else SearchIndexRun.organization_id.is_(None)
    )


def _tenant_row(organization_id: int | None) -> ColumnElement[bool]:
    return (
        SearchTenantSpace.organization_id == organization_id
        if organization_id is not None
        else SearchTenantSpace.organization_id.is_(None)
    )


# --------------------------------------------------------------------------------------
# The tenant's files
# --------------------------------------------------------------------------------------


def corpus_bounds(db: Session, organization_id: int | None) -> tuple[int, int]:
    """``(highest completed file id, how many completed files)`` of one tenant.

    Index: ``ix_media_file_organization_id`` (``None`` reads NULL from the same index).
    """
    max_id, count = db.execute(
        select(func.max(MediaFile.id), func.count(MediaFile.id)).where(
            _files_of(organization_id), MediaFile.status == FileStatus.COMPLETED
        )
    ).one()
    return int(max_id or 0), int(count or 0)


def completed_ids_after(
    db: Session, organization_id: int | None, *, last_id: int, max_id: int, limit: int
) -> list[int]:
    """One keyset page of a tenant's completed file ids, ascending, ``last_id < id <= max_id``.

    Index: ``ix_media_file_organization_id`` plus the primary key for the id range.
    """
    return list(
        db.execute(
            select(MediaFile.id)
            .where(
                _files_of(organization_id),
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.id > last_id,
                MediaFile.id <= max_id,
            )
            .order_by(MediaFile.id)
            .limit(limit)
        ).scalars()
    )


class FileStanding(NamedTuple):
    """What Postgres says about one file a move was asked to copy."""

    id: int
    completed: bool
    organization_id: int | None


def file_standing(db: Session, file_uuids: list[str]) -> dict[str, FileStanding]:
    """``uuid -> standing`` for the named files that exist.

    One set read (``uuid = ANY``), never a query per file. Index: ``media_file.uuid`` (unique).
    A uuid missing from the result is a file Postgres no longer holds.
    """
    if not file_uuids:
        return {}
    rows = db.execute(
        select(MediaFile.uuid, MediaFile.id, MediaFile.status, MediaFile.organization_id).where(
            MediaFile.uuid.in_([uuid_pkg.UUID(u) for u in file_uuids])
        )
    )
    return {
        str(file_uuid): FileStanding(int(file_id), status == FileStatus.COMPLETED, org_id)
        for file_uuid, file_id, status, org_id in rows
    }


# --------------------------------------------------------------------------------------
# Moves in the run table
# --------------------------------------------------------------------------------------


def open_move(db: Session, organization_id: int | None) -> SearchIndexRun | None:
    """The tenant's move that has not ended, if any.

    Index: ``uq_search_index_run_open_move_org`` or ``_personal`` (the predicate is the
    index's own text, and at most one row can match).
    """
    return db.execute(
        select(SearchIndexRun).where(text(OPEN_MOVE_SQL), _runs_of(organization_id))
    ).scalar_one_or_none()


def tenant_runs(
    db: Session, organization_id: int | None, *, before: tuple[datetime, int] | None, limit: int
) -> list[SearchIndexRun]:
    """A tenant's moves, newest first, keyset-paged by ``(created_at, id)``.

    Index: ``ix_search_index_run_tenant_created``. ``limit`` is bounded by the caller.
    """
    stmt = (
        select(SearchIndexRun)
        .where(SearchIndexRun.kind == "tenant_move", _runs_of(organization_id))
        .order_by(SearchIndexRun.created_at.desc(), SearchIndexRun.id.desc())
    )
    if before is not None:
        stmt = stmt.where(tuple_(SearchIndexRun.created_at, SearchIndexRun.id) < before)
    return list(db.execute(stmt.limit(limit)).scalars())


def swapped_moves(db: Session, *, limit: int) -> list[SearchIndexRun]:
    """Moves inside their rollback window, oldest first (bounded by ``limit``).

    Index: ``ix_search_index_run_swapped_moves``.
    """
    return list(
        db.execute(
            select(SearchIndexRun)
            .where(text(SWAPPED_MOVE_SQL))
            .order_by(SearchIndexRun.swapped_at, SearchIndexRun.id)
            .limit(limit)
        ).scalars()
    )


# --------------------------------------------------------------------------------------
# Tenant and space rows a move changes
# --------------------------------------------------------------------------------------


def space_by_id(db: Session, space_id: int) -> SearchEmbeddingSpace | None:
    """One space by integer key. Index: the primary key."""
    return db.get(SearchEmbeddingSpace, space_id)


def spaces_by_ids(db: Session, ids: set[int]) -> dict[int, SearchEmbeddingSpace]:
    """Several spaces by integer key in one read (a page of runs names at most two each).

    Index: the primary key (``id = ANY``).
    """
    if not ids:
        return {}
    rows = db.execute(select(SearchEmbeddingSpace).where(SearchEmbeddingSpace.id.in_(ids)))
    return {space.id: space for space in rows.scalars()}


def organization_uuids(db: Session, ids: set[int]) -> dict[int, uuid_pkg.UUID]:
    """Public ids of several organizations in one read. Index: the primary key."""
    if not ids:
        return {}
    rows = db.execute(select(Organization.id, Organization.uuid).where(Organization.id.in_(ids)))
    return {int(org_id): org_uuid for org_id, org_uuid in rows}


def pin_unassigned_organizations(db: Session, space_id: int) -> list[int]:
    """Give every organization without its own row a row on ``space_id``; returns their ids.

    An organization without a row follows the personal row, so a move of the personal scope would
    drag it along (and a stale cache entry of its own would not notice the flip). Pinning it first
    keeps it where its data is. One ``INSERT ... SELECT``, idempotent against a concurrent pin
    (``uq_search_tenant_space_org``). Index: ``uq_search_tenant_space_org`` for the anti-join.
    """
    already = exists().where(SearchTenantSpace.organization_id == Organization.id)
    stmt = (
        pg_insert(SearchTenantSpace)
        .from_select(
            ["uuid", "organization_id", "space_id"],
            select(func.gen_random_uuid(), Organization.id, literal(space_id)).where(~already),
        )
        .on_conflict_do_nothing(
            index_elements=[SearchTenantSpace.organization_id],
            index_where=SearchTenantSpace.organization_id.is_not(None),
        )
        .returning(SearchTenantSpace.organization_id)
    )
    return [int(org_id) for (org_id,) in db.execute(stmt)]


def clear_pending(db: Session, organization_id: int | None, pending_space_id: int) -> bool:
    """Drop a tenant's pending space if it is still ``pending_space_id`` (a cancelled move).

    Index: the tenant's unique partial index. ``False`` when nothing was pending there.
    """
    result = cast(
        CursorResult[Any],
        db.execute(
            update(SearchTenantSpace)
            .where(
                _tenant_row(organization_id), SearchTenantSpace.pending_space_id == pending_space_id
            )
            .values(pending_space_id=None, updated_at=func.now())
        ),
    )
    return result.rowcount == 1
