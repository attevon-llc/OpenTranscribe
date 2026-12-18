"""The read of the recovery sweep's task marking: the repository layer. Nothing here commits."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import Task


def tasks_by_ids(db: Session, task_ids: Collection[str]) -> list[Task]:
    """The task rows named by ``task_ids`` in one statement; ids with no row are absent."""
    if not task_ids:
        return []
    return list(db.execute(select(Task).where(Task.id.in_(list(task_ids)))).scalars().all())
