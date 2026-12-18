"""Celery side of a copy-mode chunk rebuild (#1076 SQ-M): watch the ``_reindex``, then finalize.

The service side is ``services/search/copy_rebuild.py``. The poll task holds no worker while
the cluster copies: each tick asks the tasks API once and, while the copy runs, re-queues itself
with a countdown until a deadline. The deadline travels in the message (a small payload; the
run's state stays in Postgres). On completion the run counts its one "batch" and the shared
``finalize_chunk_rebuild_task`` does catch-up, verify and swap. No database session is opened
here beyond the run-record calls, each its own short session.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.celery import celery_app
from app.core.queues import UtilityPriority
from app.core.task_policy import OneShotTask
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import copy_rebuild
from app.services.search.chunk_rebuild_run import RebuildRun
from app.services.search.chunk_rebuild_run import RebuildState
from app.services.search.copy_rebuild import CopyState

logger = logging.getLogger(__name__)

#: Seconds between two asks of the tasks API.
POLL_SECONDS = 15

#: How long a copy may run before it is cancelled and the run fails.
COPY_DEADLINE_SECONDS = 6 * 3600


def begin_copy(run: RebuildRun) -> dict[str, Any]:
    """Start the ``_reindex`` of a freshly begun copy run and queue its first poll.

    The run's single "batch" is the copy itself, so the hourly maintenance does not mistake a
    copy in flight for a build whose batches all finished.
    """
    try:
        os_task_id = copy_rebuild.start_reindex(run)
    except OpenSearchException:
        logger.exception("Copy rebuild %s could not start its _reindex", run.run_id)
        chunk_rebuild.fail(run, "The copy could not be started.")
        return {"status": "failed", "run_id": run.run_id}
    run.total_batches = 1
    runs.save_run(run)
    poll_chunk_copy_task.apply_async(
        args=[run.run_id, os_task_id, time.time() + COPY_DEADLINE_SECONDS],
        countdown=POLL_SECONDS,
    )
    return {"status": "copying", "run_id": run.run_id}


@celery_app.task(
    name="search.chunk_copy_poll", base=OneShotTask, priority=UtilityPriority.BACKGROUND
)
def poll_chunk_copy_task(run_id: str, os_task_id: str, deadline: float) -> dict[str, Any]:
    """One tick: finalize when the copy is done, fail it past the deadline, else poll again."""
    from app.tasks.search.chunk_rebuild_task import finalize_chunk_rebuild_task

    run = runs.load_run(run_id)
    if run is None or run.state != RebuildState.BUILDING.value or runs.active_run_id() != run_id:
        return {"status": "stood_down"}
    try:
        progress = copy_rebuild.poll(os_task_id)
    except OpenSearchException:
        # An outage of the cluster is not a verdict on the copy: ask again until the deadline.
        logger.warning("Copy rebuild %s could not read its _reindex task", run_id, exc_info=True)
        progress = copy_rebuild.CopyProgress(CopyState.RUNNING)
    if progress.state == CopyState.DONE:
        runs.count_batch_done(run_id)
        finalize_chunk_rebuild_task.delay(run_id)
        return {"status": "copied", "documents": progress.created}
    if progress.state == CopyState.FAILED:
        logger.error("Copy rebuild %s failed: %s", run_id, progress.detail)
        chunk_rebuild.fail(run, "The copy into the new index failed.")
        return {"status": "failed"}
    if time.time() >= deadline:
        try:
            copy_rebuild.cancel_reindex(os_task_id)
        except OpenSearchException:
            logger.warning("Could not cancel _reindex task %s", os_task_id, exc_info=True)
        chunk_rebuild.fail(run, "The copy into the new index did not finish in time.")
        return {"status": "deadline"}
    poll_chunk_copy_task.apply_async(args=[run_id, os_task_id, deadline], countdown=POLL_SECONDS)
    return {"status": "running", "created": progress.created, "total": progress.total}
