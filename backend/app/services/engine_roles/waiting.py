"""The persisted "waiting for <role>" state of a task, on its existing ``Task`` row.

No parallel status system: a parked task is its own ``Task`` row with status ``waiting``
(``task_utils.TASK_STATUS_WAITING``) and an ``error_message`` written ONLY by
:func:`waiting_message`, a fixed sentence that also names the role and reason codes so the
re-drive and the API read them back with :func:`parse_waiting` (the one reader; the two are
pinned against each other by ``tests/unit/engine_roles/test_engine_roles.py``). ``waiting`` is not an active
status, so the file's one-active-row-per-step index (``v448``) lets the re-driven run open a
new row, and neither the search-index sweep nor the post-transcription recovery treats a waiting
row as failed (they leave it to ``redrive``).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.services.engine_roles.roles import ROLE_LABELS
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import REASON_SENTENCES
from app.services.engine_roles.unavailable import RoleUnavailable
from app.services.engine_roles.unavailable import UnavailableReason

logger = logging.getLogger(__name__)

_PATTERN = re.compile(r"^Waiting for .+ \[(?P<role>[a-z]+\.[a-z_]+)/(?P<reason>[a-z_]+)\]$")


@dataclass(frozen=True)
class WaitingState:
    """What a waiting row waits for.

    Attributes:
        role: The engine role.
        reason: Why it was not serving when the task gave up retrying.
    """

    role: EngineRole
    reason: UnavailableReason

    @property
    def display(self) -> str:
        """The English sentence for a client: ``Waiting for search embeddings: ...``."""
        return f"Waiting for {ROLE_LABELS[self.role]}: {REASON_SENTENCES[self.reason]}"


def waiting_message(state: WaitingState) -> str:
    """The ``Task.error_message`` of a waiting row: the display sentence plus its codes."""
    return f"{state.display} [{state.role.value}/{state.reason.value}]"


def parse_waiting(error_message: str | None) -> WaitingState | None:
    """The state :func:`waiting_message` wrote, or None for any other text."""
    match = _PATTERN.match(error_message or "")
    if match is None:
        return None
    try:
        return WaitingState(EngineRole(match["role"]), UnavailableReason(match["reason"]))
    except ValueError:
        return None


def mark_waiting(db: Session, task_id: str, unavailable: RoleUnavailable) -> WaitingState:
    """Park ``task_id``'s row as waiting for ``unavailable.role``; commits.

    Returns:
        The state written.
    """
    from app.services.jobs.task_status import update_task_status
    from app.utils.task_utils import TASK_STATUS_WAITING

    state = WaitingState(unavailable.role, unavailable.reason)
    update_task_status(db, task_id, TASK_STATUS_WAITING, error_message=waiting_message(state))
    logger.warning(
        "Task %s is waiting for engine role %s (%s); it is re-queued when the role is ready",
        task_id,
        state.role.value,
        state.reason.value,
    )
    return state


def task_display_fields(error_message: str | None) -> dict[str, str] | None:
    """The pre-formatted fields a client shows for a row waiting (or retrying) on a role.

    Returns:
        ``{"waiting_for", "waiting_reason", "waiting_display"}`` (role key, reason code, English
        sentence) when the row's message is a waiting message, else None. The SPA translates by
        the two codes and falls back to the sentence.
    """
    state = parse_waiting(error_message)
    if state is None:
        return None
    return {
        "waiting_for": state.role.value,
        "waiting_reason": state.reason.value,
        "waiting_display": state.display,
    }
