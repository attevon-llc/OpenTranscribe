"""The admin view of engine roles: each role's health and the work waiting on it.

One cached ``/healthz`` read (``health.engine_role_health``) and one grouped query over the
waiting rows (``idx_task_status``), so the admin page costs the same however much is waiting.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.media import Task
from app.services.engine_roles.health import engine_role_health
from app.services.engine_roles.roles import ROLE_LABELS
from app.services.engine_roles.waiting import parse_waiting
from app.utils.task_utils import TASK_STATUS_WAITING

#: The states a role is shown with when the engine named none of its own.
_STATE_DISPLAY = {
    "ready": "Ready",
    "unreachable": "Engine unreachable",
    "not_served": "Not served",
    "not_ready": "Not ready",
}


def waiting_counts(db: Session) -> Counter[str]:
    """Waiting rows per role key."""
    rows = (
        db.query(Task.error_message, func.count())
        .filter(Task.status == TASK_STATUS_WAITING)
        .group_by(Task.error_message)
        .all()
    )
    counts: Counter[str] = Counter()
    for message, count in rows:
        state = parse_waiting(message)
        if state is not None:
            counts[state.role.value] += int(count)
    return counts


def role_status_report(db: Session) -> list[dict[str, Any]]:
    """One entry per role, in contract order, with pre-formatted display fields.

    Returns:
        ``[{"role", "label", "ready", "state", "state_display", "detail", "waiting"}]``.
    """
    health = engine_role_health()
    waiting = waiting_counts(db)
    report: list[dict[str, Any]] = []
    for role, entry in health.items():
        report.append(
            {
                "role": role.value,
                "label": ROLE_LABELS[role],
                "ready": entry.ready,
                "state": entry.state,
                "state_display": _STATE_DISPLAY.get(
                    entry.state, entry.state.replace("_", " ").capitalize()
                ),
                "detail": entry.detail,
                "waiting": waiting.get(role.value, 0),
            }
        )
    return report
