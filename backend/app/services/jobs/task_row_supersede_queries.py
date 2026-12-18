"""Statements behind the superseded-task-row rules (issue #1185).

The rules and the sweep that applies them are in ``task_row_supersede``; this is the SQL.
A ``task`` row stays ``pending`` / ``in_progress`` after a newer ``completed`` row of the same
``task_type`` and ``media_file_id`` exists; each function here reads or writes with one
statement, takes the session first and never commits.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

from sqlalchemy import case
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import true
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm import aliased
from sqlalchemy.sql.expression import Exists
from sqlalchemy.sql.expression import ScalarSelect

from app.models.media import MediaFile
from app.models.task import TASK_ACTIVE_INDEX
from app.models.task import Task

ACTIVE_STATUSES = ("pending", "in_progress")
_STATUS_FAILED = "failed"
_STATUS_COMPLETED = "completed"
_SUPERSEDED_PREFIX = "superseded by "


def is_active_row_conflict(exc: IntegrityError) -> bool:
    """Whether ``exc`` is the one-active-row-per-file-step index refusing a second active row.

    Every other integrity error (the primary key of a re-delivered task, a foreign key) is a
    different situation with a different answer, so the callers that tolerate this one match on
    the index name instead of catching ``IntegrityError`` wholesale.
    """
    diag = getattr(exc.orig, "diag", None)
    name = getattr(diag, "constraint_name", None) or ""
    return TASK_ACTIVE_INDEX in (name or str(exc.orig))


def superseded_reason(superseded_by: str) -> str:
    """The ``error_message`` a superseded row carries."""
    return f"{_SUPERSEDED_PREFIX}{superseded_by}"


def _newest_completed_after(old: type[Task]) -> ScalarSelect[int]:
    """Scalar subquery: id of the newest ``completed`` row of ``old``'s step created after it."""
    newer = aliased(Task)
    return (
        select(newer.id)
        .where(
            newer.media_file_id == old.media_file_id,
            newer.task_type == old.task_type,
            newer.status == _STATUS_COMPLETED,
            newer.created_at > old.created_at,
        )
        .order_by(newer.created_at.desc(), newer.id.desc())
        .limit(1)
        .correlate(old)
        .scalar_subquery()
    )


def superseded_active_rows(db: Session, limit: int | None = None) -> list[tuple[str, str, str]]:
    """Active rows that a newer completed row of the same file and step has superseded.

    Args:
        db: Database session.
        limit: Cap on the rows returned (oldest first); None for all of them.

    Returns:
        ``(task id, task_type, id of the completed row that supersedes it)`` tuples.
    """
    by_id = _newest_completed_after(Task)
    stmt = (
        select(Task.id, Task.task_type, by_id.label("by_id"))
        .where(
            Task.status.in_(ACTIVE_STATUSES),
            Task.media_file_id.is_not(None),
            by_id.is_not(None),
        )
        .order_by(Task.created_at, Task.id)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    return [(str(r[0]), str(r[1]), str(r[2])) for r in db.execute(stmt).all()]


def count_superseded_active_rows(db: Session) -> int:
    """How many rows :func:`resolve_superseded_task_rows` would resolve right now."""
    by_id = _newest_completed_after(Task)
    stmt = select(func.count()).where(
        Task.status.in_(ACTIVE_STATUSES), Task.media_file_id.is_not(None), by_id.is_not(None)
    )
    return int(db.execute(stmt).scalar() or 0)


def fail_superseded_active_rows(db: Session, task_ids: list[str]) -> list[tuple[str, str, str]]:
    """Mark the named rows ``failed`` in one statement, each only if it is still active.

    The status predicate keeps this from clobbering a row a concurrent writer finished
    (completed, failed, cancelled) between the read and this write, and the row must still
    have a newer completed sibling; the reason names the newest one, read in the same
    statement. Returns ``(task id, task_type, reason)`` for each row it changed.
    """
    if not task_ids:
        return []
    now = datetime.now(UTC)
    by_id = _newest_completed_after(Task)
    result = db.execute(
        update(Task)
        .where(Task.id.in_(task_ids), Task.status.in_(ACTIVE_STATUSES), by_id.is_not(None))
        .values(
            status=_STATUS_FAILED,
            error_message=func.concat(_SUPERSEDED_PREFIX, by_id),
            completed_at=func.coalesce(Task.completed_at, now),
            updated_at=now,
        )
        .returning(Task.id, Task.task_type, Task.error_message)
        .execution_options(synchronize_session=False)
    )
    return [(str(r[0]), str(r[1]), str(r[2])) for r in result.all()]


def clear_active_task_pointers(db: Session, task_ids: list[str]) -> None:
    """Clear ``active_task_id`` (and the start stamp) of every file that still names one of them."""
    if not task_ids:
        return
    db.execute(
        update(MediaFile)
        .where(MediaFile.active_task_id.in_(task_ids))
        .values(active_task_id=None, task_started_at=None)
        .execution_options(synchronize_session=False)
    )


def _slot_taken_and_superseded() -> tuple[Exists, Exists]:
    """Correlated predicates on ``Task``: another active row holds the step, a newer one completed."""
    other = aliased(Task)
    slot_taken = (
        select(other.id)
        .where(
            other.media_file_id == Task.media_file_id,
            other.task_type == Task.task_type,
            other.status.in_(ACTIVE_STATUSES),
            other.id != Task.id,
        )
        .correlate(Task)
        .exists()
    )
    newer = aliased(Task)
    superseded = (
        exists()
        .where(
            newer.media_file_id == Task.media_file_id,
            newer.task_type == Task.task_type,
            newer.status == _STATUS_COMPLETED,
            newer.created_at > Task.created_at,
        )
        .correlate(Task)
    )
    return slot_taken, superseded


def reopen_if_slot_free(
    db: Session, task: Task, values: dict[str, object], *, only_from: str | None = None
) -> bool:
    """Reopen a finished row as active, unless that would be wrong or pointless.

    One conditional ``UPDATE`` that refuses when

    * ``only_from`` is given and the row's status is no longer it (a second claim of the same
      row loses, which makes a re-drive idempotent), or

    * another active row of the row's file and step holds the slot (a retry that finds a newer
      run already active is dropped instead of tripping the one-active-row index, ``v448``), or
    * a NEWER ``completed`` row of the same file and step exists: the row is superseded, so
      :func:`resolve_superseded_task_rows` would fail it again on its next run.

    The index is the backstop for two reopens racing: Postgres checks it at the statement, so
    the loser's UPDATE raises; that is the same refusal. The statement runs in a SAVEPOINT, so
    only the loser is rolled back and whatever the caller staged but has not committed (a
    batch of earlier resets, say) is kept. Otherwise commits nothing. Returns False when refused.
    """
    slot_taken, superseded = _slot_taken_and_superseded()
    nested = db.begin_nested()
    try:
        result = db.execute(
            update(Task)
            .where(Task.id == task.id, ~slot_taken, ~superseded)
            .where(Task.status == only_from if only_from is not None else true())
            .values(**values)
            .execution_options(synchronize_session=False)
        )
    except IntegrityError as exc:
        nested.rollback()
        if not is_active_row_conflict(exc):
            raise
        return False
    except BaseException:
        nested.rollback()
        raise
    nested.commit()
    db.expire(task)
    return bool(getattr(result, "rowcount", 0))


def supersede_active_siblings(
    db: Session, *, media_file_id: int, task_type: str, by_task_id: str
) -> list[str]:
    """Fail the other active rows of a file's step because ``by_task_id`` is replacing them.

    Used when a new row is about to be inserted, in the same transaction, so the one-active-row
    index admits it. Does not commit and does not count the metric: the caller counts what it
    got back once its own commit has landed.

    Returns:
        The ids of the rows that were failed.
    """
    now = datetime.now(UTC)
    result = db.execute(
        update(Task)
        .where(
            Task.media_file_id == media_file_id,
            Task.task_type == task_type,
            Task.status.in_(ACTIVE_STATUSES),
            Task.id != by_task_id,
        )
        .values(
            status=_STATUS_FAILED,
            error_message=superseded_reason(by_task_id),
            completed_at=func.coalesce(Task.completed_at, now),
            updated_at=now,
        )
        .returning(Task.id)
        .execution_options(synchronize_session=False)
    )
    return [str(r[0]) for r in result.all()]


def reopen_pending_if_slot_free(db: Session, messages: dict[str, str]) -> set[str]:
    """Reopen finished rows as ``pending`` with one ``error_message`` each, in one statement.

    The batch form of :func:`reopen_if_slot_free` with the same two refusals (another active
    row holds the file's step, or a newer ``completed`` row supersedes it). The rows must name
    distinct ``(media_file_id, task_type)`` steps: the slot check cannot see a row reopened by
    the same statement. A row that loses a race to a concurrent creator makes the index refuse
    the statement; the savepoint rolls back only it, nothing is reopened, and the next sweep
    tries again. Commits nothing. Returns the ids reopened.
    """
    if not messages:
        return set()
    slot_taken, superseded = _slot_taken_and_superseded()
    nested = db.begin_nested()
    try:
        result = db.execute(
            update(Task)
            .where(Task.id.in_(list(messages)), ~slot_taken, ~superseded)
            .values(
                status="pending",
                error_message=case(messages, value=Task.id),
                completed_at=None,
                updated_at=datetime.now(UTC),
            )
            .returning(Task.id)
            .execution_options(synchronize_session=False)
        )
        reopened = {str(r[0]) for r in result.all()}
    except IntegrityError as exc:
        nested.rollback()
        if not is_active_row_conflict(exc):
            raise
        return set()
    except BaseException:
        nested.rollback()
        raise
    nested.commit()
    return reopened
