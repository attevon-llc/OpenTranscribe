"""Task bookkeeping helpers: task status names and the failure text a task records."""

import logging

from sqlalchemy.exc import SQLAlchemyError

from app.core.enums import TaskStatus

logger = logging.getLogger(__name__)

# Task status names; the values live in ``TaskStatus``.
TASK_STATUS_PENDING = TaskStatus.PENDING
TASK_STATUS_IN_PROGRESS = TaskStatus.IN_PROGRESS
TASK_STATUS_COMPLETED = TaskStatus.COMPLETED
TASK_STATUS_FAILED = TaskStatus.FAILED
TASK_STATUS_SKIPPED = TaskStatus.SKIPPED
TASK_STATUS_WAITING = TaskStatus.WAITING


def task_error_text(exc: BaseException) -> str:
    """The text a task records for a failure: the class name alone for a database error.

    A ``SQLAlchemyError``'s text quotes the statement and its bound parameters.
    """
    return type(exc).__name__ if isinstance(exc, SQLAlchemyError) else str(exc)
