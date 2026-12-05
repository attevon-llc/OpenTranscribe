"""Repository layer of ``search_index_run`` (#1232 Lane A, owner D7). All of its SQL lives here.

Each function takes the caller's session and never commits; ``chunk_rebuild_run`` opens one
short session per call. Every query names the index it uses
(``tests/unit/test_search_index_run_query_plans.py`` reads the plans).
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any
from typing import cast

from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import tuple_
from sqlalchemy import update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.models.search_index_run import ACTIVE_STATES_SQL
from app.models.search_index_run import SearchIndexRun

#: Columns a run's owner may move after it was created.
MUTABLE_COLUMNS = frozenset(
    {"state", "build_pipeline", "total_batches", "error", "swapped_at", "finished_at"}
)


def insert_run(db: Session, **values: Any) -> SearchIndexRun:
    """Insert one run. The one-active partial unique index makes this the claim.

    Raises:
        IntegrityError: another run is active (``uq_search_index_run_one_active``).
    """
    row = SearchIndexRun(**values)
    db.add(row)
    db.flush()
    return row


def get_run(db: Session, run_uuid: uuid_pkg.UUID) -> SearchIndexRun | None:
    """One run by public id. Index: ``uq_search_index_run_uuid``."""
    return db.execute(
        select(SearchIndexRun).where(SearchIndexRun.uuid == run_uuid)
    ).scalar_one_or_none()


def active_run(db: Session) -> SearchIndexRun | None:
    """The run holding the slot. Index: ``uq_search_index_run_one_active`` (partial).

    The predicate is the index's own text, so the planner proves the implication; a tenant move
    inside its rollback window does not hold the slot (v477).
    """
    return db.execute(select(SearchIndexRun).where(text(ACTIVE_STATES_SQL))).scalar_one_or_none()


def update_run(db: Session, run_uuid: uuid_pkg.UUID, **values: Any) -> int:
    """Move the mutable columns of one run. Index: ``uq_search_index_run_uuid``.

    Raises:
        ValueError: a column outside :data:`MUTABLE_COLUMNS` was named.
    """
    unknown = set(values) - MUTABLE_COLUMNS
    if unknown:
        raise ValueError(f"Not mutable on a run: {sorted(unknown)}")
    # SQLAlchemy documents that an UPDATE executes to a CursorResult, which carries rowcount.
    result = cast(
        CursorResult[Any],
        db.execute(update(SearchIndexRun).where(SearchIndexRun.uuid == run_uuid).values(**values)),
    )
    return int(result.rowcount or 0)


def list_runs(
    db: Session, *, before: tuple[datetime, int] | None, limit: int
) -> list[SearchIndexRun]:
    """The run history, newest first, keyset-paged by ``(created_at, id)``.

    Index: ``ix_search_index_run_created``. ``limit`` is bounded by the caller.
    """
    stmt = select(SearchIndexRun).order_by(
        SearchIndexRun.created_at.desc(), SearchIndexRun.id.desc()
    )
    if before is not None:
        stmt = stmt.where(tuple_(SearchIndexRun.created_at, SearchIndexRun.id) < before)
    return list(db.execute(stmt.limit(limit)).scalars())
