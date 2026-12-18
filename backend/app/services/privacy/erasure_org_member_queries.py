"""SQL of the org-member erasure's re-run state (#1355).

The repository layer of :mod:`app.services.privacy.erasure_org_member_rerun`. Every function takes
the session first and never commits. Plans:
``tests/unit/privacy/test_erasure_org_member_plans.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import ScalarSelect
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.comment import Comment
from app.models.media import MediaFile
from app.models.task import Task


def owned_since(model: Any, ts_name: str) -> ColumnElement[Any]:
    """When the row's CURRENT owner got it: the transfer's ``owner_since``, else its creation."""
    ts: ColumnElement[Any] = getattr(model, ts_name)
    stamp = getattr(model, "owner_since", None)
    return ts if stamp is None else func.coalesce(stamp, ts)


def ids_acquired_after(
    db: Session, model: Any, column: Any, user_id: int, organization_id: int, cutoff: datetime
) -> list[Any]:
    """``column`` of the ``model`` rows ``user_id`` was handed in the organization after ``cutoff``."""
    return [
        row[0]
        for row in db.query(column).filter(
            model.user_id == user_id,
            model.organization_id == organization_id,
            model.owner_since > cutoff,
        )
    ]


def _count_statement(
    model: Any,
    ts_name: str,
    user_id: int,
    organization_id: int,
    completed_at: datetime,
    *,
    old: bool,
) -> ScalarSelect[int]:
    ts = owned_since(model, ts_name)
    statement = select(func.count()).select_from(model).where(model.user_id == user_id)
    if model in (Comment, Task):
        org_files = select(MediaFile.id).where(MediaFile.organization_id == organization_id)
        statement = statement.where(model.media_file_id.in_(org_files))
    else:
        statement = statement.where(model.organization_id == organization_id)
    return statement.where(ts <= completed_at if old else ts.is_(None)).scalar_subquery()


def count_member_rows(
    db: Session,
    tables: Sequence[tuple[Any, str]],
    user_id: int,
    organization_id: int,
    completed_at: datetime,
) -> tuple[int, int]:
    """Count the member's rows in the organization as ``(old, untimed)``.

    ``old`` is the rows over ``tables`` (``model``, timestamp attribute) created at or before
    ``completed_at``; ``untimed`` those with a NULL timestamp. One statement for every table (a scalar subquery each). ``Comment`` and ``Task`` follow their
    file's tenant.
    """
    row = db.execute(
        select(
            *[
                _count_statement(m, ts, user_id, organization_id, completed_at, old=True)
                for m, ts in tables
            ],
            *[
                _count_statement(m, ts, user_id, organization_id, completed_at, old=False)
                for m, ts in tables
            ],
        )
    ).one()
    half = len(tables)
    return sum(int(c or 0) for c in row[:half]), sum(int(c or 0) for c in row[half:])
