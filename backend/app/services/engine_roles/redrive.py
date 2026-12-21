"""Re-queue tasks that wait on an engine role once the role reports ready.

Run by ``system.health_check`` (every 10 minutes, under its task lock). Each pass:

* returns after one indexed query when nothing waits (``idx_task_status``);
* asks each (task type, role) pair's readiness once, and only for a ready one reads its waiting
  rows, oldest first, at most ``batch`` in all, so a recovered engine is not handed the whole
  backlog at once;
* claims each row with one conditional ``UPDATE`` (``reopen_if_slot_free(only_from="waiting")``):
  a second pass, or a newer run of the same step, loses the claim, so a row is re-sent at most
  once per pass;
* spaces the dispatches ``spacing_s`` apart (Celery ``countdown``), so they reach the engine as a
  trickle, not a thundering herd;
* re-drives one row at most ``max_redrives`` times (a Redis counter per task id, like
  ``engine_deadline_retry``); after that the row is failed with a fixed sentence, so a role that
  reports ready but keeps failing cannot cycle forever. The user's own retry still works.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC
from datetime import datetime
from typing import Final

from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.core.constants.engine_roles import ENGINE_ROLE_MAX_REDRIVES
from app.core.constants.engine_roles import ENGINE_ROLE_REDRIVE_BATCH
from app.core.constants.engine_roles import ENGINE_ROLE_REDRIVE_SPACING_S
from app.models.task import Task
from app.services.engine_roles.redrive_queries import count_waiting
from app.services.engine_roles.redrive_queries import media_file_of
from app.services.engine_roles.redrive_queries import waiting_rows_by_role
from app.services.engine_roles.roles import ROLE_LABELS
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.targets import RedriveTarget
from app.services.engine_roles.waiting import WaitingState
from app.services.engine_roles.waiting import parse_waiting
from app.services.engine_roles.waiting import waiting_message
from app.services.jobs.task_row_supersede_queries import reopen_if_slot_free
from app.services.jobs.task_status import settle_task_row_if
from app.utils.task_utils import TASK_STATUS_FAILED
from app.utils.task_utils import TASK_STATUS_PENDING
from app.utils.task_utils import TASK_STATUS_WAITING

logger = logging.getLogger(__name__)

_COUNT_KEY = "engine_role_redrives:{task_id}"
#: A waiting row older than this has its counter forgotten; it is re-driven afresh.
_COUNT_TTL_S: Final = 7 * 24 * 3600


def requeued_message(role: EngineRole) -> str:
    """The fixed sentence a re-driven row carries until its task writes its own progress."""
    return f"Re-queued: {ROLE_LABELS[role]} is ready again"


def gave_up_message(role: EngineRole) -> str:
    """The fixed sentence of a row failed after its last re-drive."""
    return (
        f"Stopped waiting for {ROLE_LABELS[role]}: it kept failing after the engine "
        "reported it ready. Retry the file to try again."
    )


def _redrive_count(task_id: str) -> int | None:
    from app.core.redis import get_request_redis

    try:
        raw = get_request_redis().get(_COUNT_KEY.format(task_id=task_id))
    except RedisError:
        logger.warning("Re-drive counter unreadable for %s; not re-driving it", task_id)
        return None
    return int(raw) if raw else 0


def _count_redrive(task_id: str) -> None:
    from app.core.redis import get_request_redis

    key = _COUNT_KEY.format(task_id=task_id)
    try:
        pipe = get_request_redis().pipeline()
        pipe.incr(key)
        pipe.expire(key, _COUNT_TTL_S)
        pipe.execute()
    except RedisError:
        logger.warning("Re-drive counter not written for %s", task_id, exc_info=True)


def _set_status_from(
    db: Session, task_id: str, *, from_status: str, to_status: str, message: str, done: bool
) -> bool:
    claimed = settle_task_row_if(
        db,
        task_id,
        from_status=from_status,
        to_status=to_status,
        error_message=message,
        completed=done,
    )
    db.commit()
    return claimed


def _redrive_row(
    db: Session,
    row: Task,
    state: WaitingState,
    target: RedriveTarget,
    *,
    countdown: int,
    max_redrives: int,
) -> str:
    """Re-drive one waiting row. Returns ``redriven`` | ``gave_up`` | ``skipped`` | ``failed``."""
    task_id = str(row.id)
    count = _redrive_count(task_id)
    if count is None:
        return "skipped"
    if count >= max_redrives:
        gave_up = _set_status_from(
            db,
            task_id,
            from_status=TASK_STATUS_WAITING,
            to_status=TASK_STATUS_FAILED,
            message=gave_up_message(state.role),
            done=True,
        )
        return "gave_up" if gave_up else "skipped"
    media_file = media_file_of(db, row.media_file_id) if row.media_file_id is not None else None
    if media_file is None:
        return "skipped"
    reopened = reopen_if_slot_free(
        db,
        row,
        {
            "status": TASK_STATUS_PENDING,
            "progress": 0.0,
            "error_message": requeued_message(state.role),
            "updated_at": datetime.now(UTC),
        },
        only_from=TASK_STATUS_WAITING,
    )
    db.commit()
    if not reopened:
        return "skipped"
    try:
        target.dispatch(task_id, media_file, countdown)
    except Exception:  # boundary: a broker publish failure puts the row back to wait
        logger.exception("Re-drive of %s (%s) could not be queued", task_id, row.task_type)
        _set_status_from(
            db,
            task_id,
            from_status=TASK_STATUS_PENDING,
            to_status=TASK_STATUS_WAITING,
            message=waiting_message(state),
            done=False,
        )
        return "failed"
    _count_redrive(task_id)
    return "redriven"


def redrive_waiting(
    db: Session,
    targets: Mapping[str, RedriveTarget],
    *,
    batch: int = ENGINE_ROLE_REDRIVE_BATCH,
    spacing_s: int = ENGINE_ROLE_REDRIVE_SPACING_S,
    max_redrives: int = ENGINE_ROLE_MAX_REDRIVES,
) -> dict[str, int]:
    """One re-drive pass over ``db``.

    Args:
        db: The session.
        targets: Task type -> how to re-send it (``app.tasks.engine_roles.engine_role_targets``).
        batch: Rows re-sent (or given up) at most per pass.
        spacing_s: Seconds between two dispatches of the pass.
        max_redrives: Re-drives of one row before it is failed for good.

    Returns:
        Counts: ``redriven``, ``gave_up``, ``dispatch_failed``, ``still_waiting`` (rows of a
        role that is not ready, or beyond this pass's batch).
    """
    summary = {"redriven": 0, "gave_up": 0, "dispatch_failed": 0, "still_waiting": 0}
    total = count_waiting(db, targets)
    if total == 0:
        return summary
    by_role = waiting_rows_by_role(db, list(targets), [r.value for r in EngineRole], batch)
    for task_type, target in targets.items():
        for role in EngineRole:
            remaining = batch - summary["redriven"] - summary["gave_up"]
            if remaining <= 0:
                break
            rows = by_role.get((task_type, role.value), [])[:remaining]
            if not rows or not target.ready(role):
                continue
            for row in rows:
                state = parse_waiting(row.error_message)
                if state is None or state.role is not role:
                    continue
                countdown = summary["redriven"] * spacing_s
                outcome = _redrive_row(
                    db, row, state, target, countdown=countdown, max_redrives=max_redrives
                )
                key = "dispatch_failed" if outcome == "failed" else outcome
                if key in summary:
                    summary[key] += 1
    summary["still_waiting"] = total - summary["redriven"] - summary["gave_up"]
    if summary["redriven"] or summary["gave_up"]:
        logger.info("Engine-role re-drive: %s", summary)
    return summary
