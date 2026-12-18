"""SQL behind ``migration_scope``: completed recordings grouped by (owner, organization).

Helpers take the session first and never commit. Plan: ``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func
from sqlalchemy import select

from app.models.media import FileStatus
from app.models.media import MediaFile

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def completed_files_by_scope(
    db: Session, user_id: int | None = None
) -> list[tuple[int, int | None, int]]:
    """``(owner id, organization id, completed file count)`` per scope, ordered by the keys.

    One row per distinct (owner, organization) pair: bounded by the number of tenants and owners,
    not by files.
    """
    stmt = select(MediaFile.user_id, MediaFile.organization_id, func.count()).where(
        MediaFile.status == FileStatus.COMPLETED
    )
    if user_id is not None:
        stmt = stmt.where(MediaFile.user_id == user_id)
    stmt = stmt.group_by(MediaFile.user_id, MediaFile.organization_id).order_by(
        MediaFile.user_id, MediaFile.organization_id
    )
    return [
        (int(owner), None if org is None else int(org), int(count))
        for owner, org, count in db.execute(stmt).all()
    ]
