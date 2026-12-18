"""SQL of the durable list of centroid documents a purge still owes (v461).

The repository layer of :mod:`app.services.privacy.purge_pending`. Every function takes the
session first and never commits: the caller owns the transaction (``record`` joins the relational
purge's own, so the cluster rows and the record of their documents commit together or not at all).
Plans: ``tests/unit/privacy/test_purge_pending_plans.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import ARRAY
from sqlalchemy import String
from sqlalchemy import any_
from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from app.models.media import Task
from app.models.privacy_purge_pending import PrivacyPurgePending
from app.services.privacy.purge_queries import rowcount

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import Session


def _task_ids(task_ids: Iterable[str]) -> ColumnElement[bool]:
    return PrivacyPurgePending.task_id == any_(literal(sorted(set(task_ids)), ARRAY(String)))


def get_row(db: Session, task_id: str, *, for_update: bool = False) -> PrivacyPurgePending | None:
    """The purge's row, ``None`` when it has none; ``for_update`` locks it for the transaction."""
    return db.get(PrivacyPurgePending, task_id, with_for_update=for_update)


def insert_row(
    db: Session, task_id: str, scope: dict[str, object], cluster_uuids: list[str]
) -> None:
    """Create the purge's row; a concurrent creator's row is left as it is."""
    db.execute(
        insert(PrivacyPurgePending)
        .values(task_id=task_id, scope=scope, cluster_uuids=cluster_uuids)
        .on_conflict_do_nothing(index_elements=["task_id"])
    )


def delete_rows(db: Session, task_ids: Iterable[str]) -> int:
    """Drop the rows of the purges whose centroid documents are all gone."""
    ids = list(task_ids)
    if not ids:
        return 0
    return rowcount(db, delete(PrivacyPurgePending).where(_task_ids(ids)))


def bump_reverify(db: Session, task_ids: Iterable[str], now: datetime) -> int:
    """Record one more re-verify attempt, at ``now``, on each purge that still owes documents."""
    ids = list(task_ids)
    if not ids:
        return 0
    return rowcount(
        db,
        update(PrivacyPurgePending)
        .where(_task_ids(ids))
        .values(
            reverify_attempts=func.coalesce(PrivacyPurgePending.reverify_attempts, 0) + 1,
            last_reverify_at=now,
        ),
    )


def due_rows(
    db: Session, cutoff: datetime, limit: int
) -> list[tuple[PrivacyPurgePending, str | None]]:
    """Rows created and last re-verified before ``cutoff``, oldest first, with the task status."""
    rows = db.execute(
        select(PrivacyPurgePending, Task.status)
        .outerjoin(Task, Task.id == PrivacyPurgePending.task_id)
        .where(PrivacyPurgePending.created_at <= cutoff)
        .where(
            or_(
                PrivacyPurgePending.last_reverify_at.is_(None),
                PrivacyPurgePending.last_reverify_at <= cutoff,
            )
        )
        .order_by(PrivacyPurgePending.created_at, PrivacyPurgePending.task_id)
        .limit(limit)
    ).all()
    return [(row, status) for row, status in rows]
