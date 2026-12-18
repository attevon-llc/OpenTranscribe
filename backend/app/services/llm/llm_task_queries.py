"""Reads and writes of per-task LLM connection assignments (``llm_task_assignment``, v490).

Every function takes the request's or task's ``Session`` and plain arguments; none commits (the
caller keeps its transaction boundary), and every statement is bound and served by an index:

* by ``(user_id, task)``: ``uq_llm_task_assignment_user_task``;
* by a user's connections: the same index's leading column;
* by ``llm_config_id``: ``ix_llm_task_assignment_config``.

Whether the user may still USE an assigned connection is NOT decided here: the resolver
(``llm_factory``) re-checks access with the same predicate the active connection uses.
"""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.enums import LLMTask
from app.models.llm_task_assignment import LLMTaskAssignment
from app.models.user_llm_settings import UserLLMSettings


def find_assigned_config_id(db: Session, user_id: int, task: LLMTask) -> int | None:
    """The ENABLED connection the user assigned to ``task``, or ``None`` (the default applies).

    An assignment to a disabled connection stays stored (enabling the connection restores it)
    but is skipped here, so the task uses the default meanwhile. The join is on the connection's
    primary key, after the unique ``(user_id, task)`` index has found the one assignment row.
    """
    return db.execute(
        select(LLMTaskAssignment.llm_config_id)
        .join(UserLLMSettings, UserLLMSettings.id == LLMTaskAssignment.llm_config_id)
        .where(
            LLMTaskAssignment.user_id == user_id,
            LLMTaskAssignment.task == task.value,
            UserLLMSettings.is_enabled.is_(True),
        )
    ).scalar_one_or_none()


def list_assignments(db: Session, user_id: int) -> dict[str, UUID]:
    """``{task: connection uuid}`` for every task the user assigned (one query)."""
    rows = db.execute(
        select(LLMTaskAssignment.task, UserLLMSettings.uuid)
        .join(UserLLMSettings, UserLLMSettings.id == LLMTaskAssignment.llm_config_id)
        .where(LLMTaskAssignment.user_id == user_id)
    )
    return {str(task): uuid for task, uuid in rows}


def tasks_using_configs(
    db: Session, user_id: int, config_ids: Collection[int]
) -> dict[int, list[str]]:
    """``{connection id: [task, ...]}`` among the user's own assignments (one query)."""
    if not config_ids:
        return {}
    rows = db.execute(
        select(LLMTaskAssignment.llm_config_id, LLMTaskAssignment.task)
        .where(
            LLMTaskAssignment.user_id == user_id,
            LLMTaskAssignment.llm_config_id.in_(list(config_ids)),
        )
        .order_by(LLMTaskAssignment.task)
    )
    grouped: dict[int, list[str]] = {}
    for config_id, task in rows:
        grouped.setdefault(int(config_id), []).append(str(task))
    return grouped


def set_assignment(db: Session, user_id: int, task: LLMTask, config_id: int) -> None:
    """Assign ``config_id`` to ``task`` for the user, replacing any earlier choice (one upsert)."""
    stmt = insert(LLMTaskAssignment).values(
        user_id=user_id, task=task.value, llm_config_id=config_id
    )
    db.execute(
        stmt.on_conflict_do_update(
            constraint="uq_llm_task_assignment_user_task",
            set_={"llm_config_id": stmt.excluded.llm_config_id, "updated_at": func.now()},
        )
    )


def clear_assignment(db: Session, user_id: int, task: LLMTask) -> None:
    """Remove the user's assignment for ``task`` (the default applies again)."""
    db.execute(
        delete(LLMTaskAssignment).where(
            LLMTaskAssignment.user_id == user_id, LLMTaskAssignment.task == task.value
        )
    )


def clear_assignments_of_others(db: Session, config_id: int, *, owner_id: int) -> None:
    """Drop every assignment of ``config_id`` held by a user other than ``owner_id``.

    For the moment the owner stops sharing the connection: those users can no longer use it, and
    a pointer that does not resolve must not outlive the share (the same reason
    ``active_llm_config_id`` is cleared for them).
    """
    db.execute(
        delete(LLMTaskAssignment).where(
            LLMTaskAssignment.llm_config_id == config_id, LLMTaskAssignment.user_id != owner_id
        )
    )
