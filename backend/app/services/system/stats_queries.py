"""Aggregate reads behind the system statistics page: users, files, tasks, row counts.

One statement per function, the session first, nothing commits. The callers shape the rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import extract
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.orm import Session
from sqlalchemy.orm import load_only
from sqlalchemy.sql.elements import Label

from app.models.media import MediaFile
from app.models.media import Task
from app.models.user import User
from app.services.files.file_availability import unavailable_pred
from app.utils.task_utils import TASK_STATUS_COMPLETED
from app.utils.task_utils import TASK_STATUS_FAILED
from app.utils.task_utils import TASK_STATUS_IN_PROGRESS
from app.utils.task_utils import TASK_STATUS_PENDING


def planner_row_estimates(db: Session, table_names: Sequence[str]) -> dict[str, int | None]:
    """``{table: pg_class.reltuples}`` for each name; ``-1`` before the first vacuum, ``None`` if unknown."""
    rows = db.execute(
        text(
            "SELECT n, (SELECT reltuples::bigint FROM pg_class WHERE oid = to_regclass(n)) "
            "FROM unnest(CAST(:names AS text[])) AS n"
        ),
        {"names": list(table_names)},
    ).all()
    return {row[0]: row[1] for row in rows}


def exact_row_counts(db: Session, models: Sequence[Any]) -> Sequence[Any]:
    """``count(id)`` of each model's table, all in ONE statement (scalar subqueries)."""
    return db.execute(select(*(select(func.count(m.id)).scalar_subquery() for m in models))).one()


def user_counts(db: Session, since: datetime, *, include_breakdown: bool) -> Any | None:
    """Totals of users, plus active and superuser counts when ``include_breakdown``."""
    columns: list[Label[Any]] = [func.count().label("total")]
    if include_breakdown:
        columns += [
            func.count().filter(User.is_active.is_(True)).label("active"),
            func.count().filter(User.is_superuser.is_(True)).label("superuser"),
        ]
    columns.append(func.count().filter(User.created_at >= since).label("new"))
    return db.execute(select(*columns)).first()


def file_counts(db: Session, since: datetime, *, include_status_breakdown: bool) -> Any | None:
    """Totals, sizes and trash figures of the file table in one aggregate."""
    columns: list[Label[Any]] = [
        func.count().label("total"),
        func.count().filter(MediaFile.upload_time >= since).label("new"),
        func.coalesce(func.sum(MediaFile.duration), 0).label("total_duration"),
        func.coalesce(func.sum(MediaFile.file_size), 0).label("total_size"),
        # Trashed files (issue #1101) still hold storage until their purge, so the totals keep
        # them and these say how much of it is waiting in the trash.
        func.count().filter(unavailable_pred(include_quarantined=True)).label("trashed_files"),
        func.coalesce(
            func.sum(MediaFile.file_size).filter(unavailable_pred(include_quarantined=True)), 0
        ).label("trashed_bytes"),
    ]
    if include_status_breakdown:
        columns.extend(
            func.count().filter(MediaFile.status == status).label(status)
            for status in ("pending", "processing", "completed", "error")
        )
    return db.execute(select(*columns)).first()


def task_aggregate_row(db: Session) -> Any | None:
    """One statement over ``task`` for both the status counts and the transcription timing."""
    transcribed = (
        Task.task_type == "transcription",
        Task.status == TASK_STATUS_COMPLETED,
        Task.completed_at.isnot(None),
        Task.created_at.isnot(None),
    )
    elapsed = extract("epoch", Task.completed_at - Task.created_at)
    return db.execute(
        select(
            func.count().label("total"),
            func.count().filter(Task.status == TASK_STATUS_PENDING).label("pending"),
            func.count().filter(Task.status == TASK_STATUS_IN_PROGRESS).label("running"),
            func.count().filter(Task.status == TASK_STATUS_COMPLETED).label("completed"),
            func.count().filter(Task.status == TASK_STATUS_FAILED).label("failed"),
            func.avg(elapsed)
            .filter(
                Task.status == TASK_STATUS_COMPLETED,
                Task.completed_at.isnot(None),
                Task.created_at.isnot(None),
            )
            .label("avg_processing_time"),
            func.count().filter(*transcribed).label("timing_files"),
            func.avg(elapsed).filter(*transcribed).label("avg_secs"),
            func.min(elapsed).filter(*transcribed).label("min_secs"),
            func.max(elapsed).filter(*transcribed).label("max_secs"),
        )
    ).first()


def recent_tasks(db: Session, limit: int) -> list[Task]:
    """The newest ``limit`` tasks, only the columns the stats page shows."""
    return list(
        db.scalars(
            select(Task)
            .options(
                load_only(Task.id, Task.task_type, Task.status, Task.created_at, Task.completed_at)
            )
            .order_by(Task.created_at.desc(), Task.id.desc())
            .limit(limit)
        ).all()
    )


def completion_counts(db: Session, one_hour_ago: datetime, three_hours_ago: datetime) -> Any | None:
    """Completed-file counts over all time, the last hour and the last three, and the backlog."""
    done = (MediaFile.status == "completed", MediaFile.completed_at.isnot(None))
    return db.execute(
        select(
            func.count().filter(*done).label("total_completed"),
            func.count().filter(*done, MediaFile.completed_at > one_hour_ago).label("last_1h"),
            func.count().filter(*done, MediaFile.completed_at > three_hours_ago).label("last_3h"),
            func.count()
            .filter(MediaFile.file_size > 0, MediaFile.status.in_(["pending", "processing"]))
            .label("remaining"),
        )
    ).first()
