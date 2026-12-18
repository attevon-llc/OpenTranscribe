"""Statements behind the engine-role re-drive and the admin waiting count.

One statement per function, the session first, nothing commits (the caller does).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC
from datetime import datetime

from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.media import Task
from app.utils.task_utils import TASK_STATUS_WAITING


def count_waiting(db: Session, task_types: Collection[str]) -> int:
    """How many rows of these task types wait on an engine role."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(Task)
            .where(Task.status == TASK_STATUS_WAITING, Task.task_type.in_(list(task_types)))
        )
        or 0
    )


def waiting_rows_by_role(
    db: Session, task_types: Collection[str], roles: Collection[str], per_role: int
) -> dict[tuple[str, str], list[Task]]:
    """The oldest ``per_role`` waiting rows of each ``(task type, role)``, in ONE statement.

    A row's role is the ``[<role>/`` tag its ``error_message`` ends with; rows are ordered
    ``(updated_at, id)`` within a role.
    """
    role_of = case(
        *[(Task.error_message.like(f"%[{role}/%]"), literal(role)) for role in roles],
        else_=None,
    )
    ranked = (
        select(
            Task.id.label("task_id"),
            role_of.label("role"),
            func.row_number()
            .over(partition_by=(Task.task_type, role_of), order_by=(Task.updated_at, Task.id))
            .label("rank"),
        )
        .where(Task.status == TASK_STATUS_WAITING, Task.task_type.in_(list(task_types)))
        .subquery()
    )
    rows = db.execute(
        select(Task, ranked.c.role)
        .join(ranked, ranked.c.task_id == Task.id)
        .where(ranked.c.role.is_not(None), ranked.c.rank <= per_role)
        .order_by(Task.task_type, ranked.c.role, Task.updated_at, Task.id)
    ).all()
    out: dict[tuple[str, str], list[Task]] = {}
    for task, role in rows:
        out.setdefault((task.task_type, role), []).append(task)
    return out


def set_status_from(
    db: Session, task_id: str, *, from_status: str, to_status: str, message: str, done: bool
) -> bool:
    """Move one row from ``from_status`` to ``to_status`` if it is still there; no commit.

    Returns:
        Whether the row was claimed.
    """
    now = datetime.now(UTC)
    values: dict[str, object] = {"status": to_status, "error_message": message, "updated_at": now}
    if done:
        values["completed_at"] = now
    result = db.execute(
        update(Task)
        .where(Task.id == task_id, Task.status == from_status)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


def media_file_of(db: Session, media_file_id: int) -> MediaFile | None:
    """The file row a task belongs to."""
    return db.get(MediaFile, media_file_id)


def waiting_message_counts(db: Session) -> list[tuple[str | None, int]]:
    """``(error_message, rows)`` for every distinct message of the waiting rows."""
    rows = db.execute(
        select(Task.error_message, func.count())
        .where(Task.status == TASK_STATUS_WAITING)
        .group_by(Task.error_message)
    ).all()
    return [(message, int(count)) for message, count in rows]
