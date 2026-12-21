"""Reads and writes of ``task`` rows for the job services.

One statement per function, the session first, nothing commits. The status writes and the
recovery sweeps of ``task_status`` and ``task_detection_*`` / ``task_recovery_*`` call these;
the superseded-row rules have their own module (``task_row_supersede_queries``).
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy import update
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.core.enums import TaskStatus
from app.models.task import Task

ACTIVE_STATUSES = (TaskStatus.PENDING, TaskStatus.IN_PROGRESS)
LLM_TASK_TYPES = ("speaker_identification", "summarization", "topic_extraction")


def get_task(db: Session, task_id: str) -> Task | None:
    """One task row by its (Celery) id, or None."""
    return db.query(Task).filter(Task.id == task_id).first()


def task_status_of(db: Session, task_id: str) -> str | None:
    """The status of one task row, or None when it has none."""
    row = db.query(Task.status).filter(Task.id == task_id).first()
    return None if row is None else str(row[0])


def write_if_still_active(db: Session, task_id: str, values: dict[str, Any]) -> bool:
    """Apply ``values`` to the row only while it is ``pending`` / ``in_progress``.

    One conditional ``UPDATE`` that does not touch the session's copy of the row, so it holds
    against a reclaim another process committed since the caller read it. Returns whether a
    row matched.
    """
    result = db.execute(
        update(Task)
        .where(Task.id == task_id, Task.status.in_(ACTIVE_STATUSES))
        .values(values)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


def write_if_status(db: Session, task_id: str, from_status: str, values: dict[str, Any]) -> bool:
    """Apply ``values`` to the row only while its status is ``from_status``; no commit.

    One conditional ``UPDATE`` that does not touch the session's copy of the row, so two
    sweeps racing for the same row move it once. Returns whether the row matched.
    """
    result = db.execute(
        update(Task)
        .where(Task.id == task_id, Task.status == from_status)
        .values(values)
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))


def fail_listed_if_active(db: Session, task_ids: Collection[str], values: dict[str, Any]) -> int:
    """Apply ``values`` to exactly the listed rows that are still ``pending`` / ``in_progress``.

    A row not listed (a run dispatched after the list was read) is never touched. Returns the
    number of rows changed.
    """
    if not task_ids:
        return 0
    result = db.execute(
        update(Task)
        .where(Task.id.in_(list(task_ids)), Task.status.in_(ACTIVE_STATUSES))
        .values(values)
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def task_status_counts(db: Session, file_id: int, *, with_progress: bool = False) -> Any:
    """One row of per-status task counts for a media file (plus the mean progress on request)."""
    columns = [
        func.count().label("total"),
        func.count().filter(Task.status == TaskStatus.PENDING).label("pending"),
        func.count().filter(Task.status == TaskStatus.IN_PROGRESS).label("in_progress"),
        func.count().filter(Task.status == TaskStatus.COMPLETED).label("completed"),
        func.count().filter(Task.status == TaskStatus.FAILED).label("failed"),
    ]
    if with_progress:
        columns.append(func.coalesce(func.avg(Task.progress), 0.0).label("avg_progress"))
    return db.query(*columns).filter(Task.media_file_id == file_id).first()


def active_run_ids(db: Session, task_type: str) -> list[str]:
    """Ids of the ``pending`` / ``in_progress`` rows of one task type."""
    rows = db.query(Task.id).filter(Task.task_type == task_type, Task.status.in_(ACTIVE_STATUSES))
    return [str(row[0]) for row in rows]


# --- one file's rows ---------------------------------------------------------------------


def tasks_of_file(db: Session, file_id: int) -> list[Task]:
    """Every task row of one file."""
    return db.query(Task).filter(Task.media_file_id == file_id).all()


def tasks_of_files(db: Session, file_ids: Collection[int]) -> dict[int, list[Task]]:
    """Every task row of each file, in one query."""
    by_file: dict[int, list[Task]] = {}
    if not file_ids:
        return by_file
    for task in db.query(Task).filter(Task.media_file_id.in_(file_ids)).all():
        if task.media_file_id is not None:
            by_file.setdefault(int(task.media_file_id), []).append(task)
    return by_file


def active_tasks_of_files(db: Session, file_ids: Collection[int]) -> list[Task]:
    """The ``pending`` / ``in_progress`` rows of the given files, in one query."""
    if not file_ids:
        return []
    return (
        db.query(Task)
        .filter(Task.media_file_id.in_(file_ids), Task.status.in_(["pending", "in_progress"]))
        .all()
    )


def active_task_counts(db: Session, file_ids: Collection[int]) -> dict[int, int]:
    """How many ``pending`` / ``in_progress`` rows each file has (a file with none is absent)."""
    if not file_ids:
        return {}
    rows = (
        db.query(Task.media_file_id, func.count(Task.id))
        .filter(Task.media_file_id.in_(file_ids), Task.status.in_(["pending", "in_progress"]))
        .group_by(Task.media_file_id)
        .all()
    )
    return {int(file_id): int(count) for file_id, count in rows}


def active_task_count(db: Session, file_id: int) -> int:
    """How many ``pending`` / ``in_progress`` rows one file has."""
    return int(
        db.query(Task)
        .filter(Task.media_file_id == file_id, Task.status.in_(["pending", "in_progress"]))
        .count()
    )


def file_ids_with_completed_task(
    db: Session, file_ids: Collection[int], task_type: str | None = None
) -> set[int]:
    """The ids among ``file_ids`` that have a ``completed`` task row (of ``task_type``, if given)."""
    if not file_ids:
        return set()
    query = db.query(Task.media_file_id).filter(
        Task.media_file_id.in_(file_ids), Task.status == "completed"
    )
    if task_type is not None:
        query = query.filter(Task.task_type == task_type)
    return {row[0] for row in query.all()}


def task_keys_in_states(
    db: Session, file_ids: Collection[int], task_types: Collection[str], statuses: Collection[str]
) -> list[Any]:
    """``(media_file_id, task_type)`` rows of the given files in one of ``statuses``."""
    return (
        db.query(Task.media_file_id, Task.task_type)
        .filter(
            Task.media_file_id.in_(file_ids),
            Task.task_type.in_(task_types),
            Task.status.in_(statuses),
        )
        .all()
    )


def task_keys_created_after(
    db: Session, file_ids: Collection[int], task_types: Collection[str], cutoff: datetime
) -> list[Any]:
    """``(media_file_id, task_type)`` rows of the given files created after ``cutoff``."""
    return (
        db.query(Task.media_file_id, Task.task_type)
        .filter(
            Task.media_file_id.in_(file_ids),
            Task.task_type.in_(task_types),
            Task.created_at > cutoff,
        )
        .all()
    )


# --- sweeps --------------------------------------------------------------------------------


def active_tasks_not_updated_since(
    db: Session, cutoff: datetime, *, limit: int, with_file: bool = False
) -> list[Task]:
    """``pending`` / ``in_progress`` rows last updated before ``cutoff`` (with their file loaded).

    Quietest first, at most ``limit``.
    """
    query = db.query(Task)
    if with_file:
        query = query.options(selectinload(Task.media_file))
    return (
        query.filter(Task.status.in_(["pending", "in_progress"]), Task.updated_at < cutoff)
        .order_by(Task.updated_at, Task.id)
        .limit(limit)
        .all()
    )


def stuck_llm_tasks(db: Session, created_before: datetime) -> list[Task]:
    """LLM task rows still ``in_progress`` although created before ``created_before``."""
    return (
        db.query(Task)
        .filter(
            Task.status == "in_progress",
            Task.task_type.in_(LLM_TASK_TYPES),
            Task.created_at < created_before,
        )
        .all()
    )


def failed_by_recovery_tasks(db: Session, marker: str, created_after: datetime) -> list[Task]:
    """LLM rows failed with an ``error_message`` starting with ``marker``, created after a cutoff."""
    return (
        db.query(Task)
        .filter(
            Task.status == "failed",
            Task.error_message.startswith(marker, autoescape=True),
            Task.task_type.in_(LLM_TASK_TYPES),
            Task.created_at > created_after,
        )
        .all()
    )
