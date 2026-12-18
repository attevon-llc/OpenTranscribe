"""The ``Task`` rows of transcription runs that the retry and recovery policy reads and ends.

Each function takes the caller's ``Session`` first and none commits: the policy's own
``session_scope`` (or the health check's) does.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.task_liveness import TRANSCRIPTION_TASK_TYPE
from app.models.media import Task
from app.utils.task_utils import TASK_STATUS_IN_PROGRESS
from app.utils.task_utils import TASK_STATUS_PENDING

_ACTIVE = (TASK_STATUS_PENDING, TASK_STATUS_IN_PROGRESS)


def find_task(db: Session, task_id: str) -> Task | None:
    """The run's ``Task`` row, or ``None``."""
    return db.query(Task).filter(Task.id == task_id).first()


def find_task_for_update(db: Session, task_id: str) -> Task | None:
    """The run's ``Task`` row under a row lock, so two recovery passes cannot both act on it."""
    return db.query(Task).filter(Task.id == task_id).with_for_update().first()


def has_newer_transcription(db: Session, file_id: int, run_id: str, created_at: datetime) -> bool:
    """Whether the file has a transcription run created after run ``run_id``."""
    return (
        db.query(Task.id)
        .filter(
            Task.media_file_id == file_id,
            Task.task_type == "transcription",
            Task.id != run_id,
            Task.created_at > created_at,
        )
        .first()
        is not None
    )


def count_active_transcription_tasks(db: Session, user_id: int) -> int:
    """How many of the user's transcription runs are pending or in progress."""
    return int(
        db.query(func.count(Task.id))
        .filter(
            Task.user_id == user_id,
            Task.task_type == "transcription",
            Task.status.in_(_ACTIVE),
        )
        .scalar()
        or 0
    )


def quiet_active_transcriptions(
    db: Session, *, updated_before: datetime, created_before: datetime
) -> list[Task]:
    """Active transcription runs whose row has been quiet and is past its reclaim grace.

    A NULL ``updated_at`` counts as quiet (a run between its dispatch commit and its queued
    marker is excluded by ``created_before``).
    """
    return (
        db.query(Task)
        .filter(
            Task.task_type == TRANSCRIPTION_TASK_TYPE,
            Task.status.in_(list(_ACTIVE)),
            or_(Task.updated_at.is_(None), Task.updated_at < updated_before),
            Task.created_at < created_before,
        )
        .all()
    )
