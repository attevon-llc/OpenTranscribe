"""Whether a summary is already queued or running for a file (#562, plan section 10.7).

Regenerating a summary costs LLM tokens (``llm_budget`` meters them) and clears the stored
summary when the task starts, so a second request while one is still working would spend the
tokens twice and race the first run's write. ``POST /files/{uuid}/summarize`` therefore answers
409 ``summary_in_progress`` BEFORE it dispatches.

The state is not new: every summary dispatch and run already reports ``queued`` / ``started`` /
``done`` / ``failed`` / ``skipped`` into the file's post-processing hash
(``services/post_processing_status``), which the file card reads. This module reads that hash. A
state older than :data:`SUMMARY_IN_FLIGHT_MAX_AGE_S` is ignored, so a worker that died with the
file marked ``started`` blocks a new request for half an hour, not for the hash's two-day expiry.

Redis trouble fails OPEN: a duplicate summary is a cost, a refused one is an outage.
"""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from redis.exceptions import RedisError

from app.core.enums import PostProcessingState
from app.core.enums import PostProcessingTask
from app.services.files.post_processing_status import read_status
from app.services.files.post_processing_status import report

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

#: The longest a summary is assumed to run before its ``queued``/``started`` mark is stale.
SUMMARY_IN_FLIGHT_MAX_AGE_S = 30 * 60

_ACTIVE = frozenset({PostProcessingState.QUEUED.value, PostProcessingState.STARTED.value})


def summary_in_flight(file_id: int, *, now: float | None = None) -> bool:
    """True when the file's summary is queued or running and the mark is not stale."""
    try:
        entry = read_status(file_id)["tasks"].get(PostProcessingTask.SUMMARY.value)
    except (RedisError, OSError):
        logger.warning("summary in-flight check unavailable for file %s", file_id, exc_info=True)
        return False
    if entry is None or entry["state"] not in _ACTIVE:
        return False
    return (time.time() if now is None else now) - float(entry["at"]) < SUMMARY_IN_FLIGHT_MAX_AGE_S


def mark_summary_queued(file_id: int, db: Session | None = None) -> None:
    """Record, just before dispatch, that a summary is queued for the file.

    ``db`` is the request's session when an endpoint queues the summary.
    """
    report(PostProcessingTask.SUMMARY, PostProcessingState.QUEUED, file_id=file_id, db=db)


def mark_summary_dispatch_failed(file_id: int, db: Session | None = None) -> None:
    """Undo :func:`mark_summary_queued` when the task could not be queued."""
    report(PostProcessingTask.SUMMARY, PostProcessingState.FAILED, file_id=file_id, db=db)
