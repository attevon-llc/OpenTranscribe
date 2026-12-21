"""Statements behind the engine-role re-drive and the admin waiting count.

One statement per function, the session first, nothing commits (the caller does).
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.task import Task
from app.services.takedown.takedown_processing_hold import under_takedown_pred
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
    ``(updated_at, id)`` within a role. A row of a file under takedown is not read (D-046): it
    stays waiting, takes no slot of the batch, and is re-driven after release.
    """
    under_takedown = (
        select(MediaFile.id)
        .where(MediaFile.id == Task.media_file_id, under_takedown_pred())
        .exists()
    )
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
        .where(
            Task.status == TASK_STATUS_WAITING,
            Task.task_type.in_(list(task_types)),
            ~under_takedown,
        )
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
