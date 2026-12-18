"""Stored playback renders (``playback.storage_mode = pre_render``).

* ``media.pre_render_playback``: render one file through the engine and keep the result beside the
  original (``services/playback/pre_render_service``). The engine's render takes minutes to hours,
  so the task does not sleep on it: each run takes one step and, while the render is pending,
  retries itself after ``PLAYBACK_PRE_RENDER_POLL_SECONDS`` (Celery docs, "Retrying": ``Task.retry``
  re-queues the task and counts against ``max_retries``). Asking the engine is what drives its job,
  so the polling is the work. An unreachable engine retries the same way.
* ``media.backfill_pre_render_playback``: the admin's "convert existing videos" action. It pages
  files by ``media_file.id`` cursor, queues a render for each one whose profile needs HLS and that
  has no stored render made for the current settings (``pre_render_service.needs_render``), and
  chains itself until the end of the library. Three phases per batch (``app/tasks/CLAUDE.md``): read
  the rows, decide, dispatch; no session is held across the dispatches.

Both run at ``CPUPriority.MAINTENANCE`` on the CPU queue.
"""

from __future__ import annotations

import logging
from typing import Any

import app.core.constants.playback as playback_constants
from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.task_policy import DurableTask
from app.core.task_policy import OneShotTask
from app.db.session_utils import session_scope
from app.engine_client import playback as engine_playback
from app.services.playback import pre_render_service
from app.services.playback import queries
from app.services.playback.settings import get_settings

logger = logging.getLogger(__name__)


@celery_app.task(
    bind=True,
    name="media.pre_render_playback",
    base=DurableTask,
    priority=CPUPriority.MAINTENANCE,
    max_retries=playback_constants.PLAYBACK_PRE_RENDER_MAX_POLLS,
)
def pre_render_playback(self: Any, file_uuid: str) -> dict[str, Any]:
    """Take one step toward the stored render of ``file_uuid``; retry while it is pending."""
    try:
        outcome = pre_render_service.advance(file_uuid)
    except engine_playback.PlaybackUnavailableError as exc:
        raise self.retry(
            countdown=playback_constants.PLAYBACK_PRE_RENDER_POLL_SECONDS, exc=exc
        ) from exc
    if outcome.step is pre_render_service.Step.PENDING:
        raise self.retry(countdown=playback_constants.PLAYBACK_PRE_RENDER_POLL_SECONDS)
    if outcome.step is pre_render_service.Step.FAILED:
        logger.warning("The engine could not pre-render file %s", file_uuid)
    return {"status": outcome.step.value, "segments": outcome.total}


@celery_app.task(name="media.backfill_pre_render_playback", base=OneShotTask)
def backfill_pre_render_playback(
    batch_size: int = playback_constants.PLAYBACK_PRE_RENDER_BACKFILL_BATCH, after_id: int = 0
) -> dict[str, int]:
    """Queue the renders of one batch of files, then chain the next batch."""
    with session_scope() as db:
        settings = get_settings(db)
        if settings.storage_mode != "pre_render":
            return {"found": 0, "queued": 0}
        rows = queries.pre_render_page(db, after_id, batch_size)

    queued = 0
    for row in rows:
        if pre_render_service.needs_render(row, settings):
            pre_render_service.queue_pre_render(row.uuid)
            queued += 1

    if len(rows) == batch_size:
        backfill_pre_render_playback.apply_async(
            kwargs={"batch_size": batch_size, "after_id": rows[-1].id},
            priority=CPUPriority.MAINTENANCE,
        )
    return {"found": len(rows), "queued": queued}
