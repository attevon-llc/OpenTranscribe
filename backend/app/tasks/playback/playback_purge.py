"""``media.purge_playback_cache``: remove one file's playback sessions and cached bytes from the engine.

Queued when a file is deleted, its account purged, taken down or quarantined, or its audio track
changes (``services/playback/purge.queue_purge``). Request paths are already closed by the
per-request database check (``queries.access_row``); this removes the bytes. The engine answers 204
whether or not it holds anything for the file, so the task is idempotent.

Retries use Celery's own ``autoretry_for`` with exponential backoff (Celery docs, "Automatic retry
for known exceptions"): 10 retries, backoff capped at 5 minutes, jitter on. After the last one the
task fails and the worker logs the failure at ERROR, which is the "gave up" signal; the engine's
cache is also bounded by its own idle TTL and is wiped at engine start.
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.task_policy import TRANSIENT_EXCEPTIONS
from app.core.task_policy import DurableTask
from app.engine_client import playback as engine_playback
from app.engine_client.client import engine_registered

logger = logging.getLogger(__name__)


@celery_app.task(
    name="media.purge_playback_cache",
    base=DurableTask,
    autoretry_for=(*TRANSIENT_EXCEPTIONS, engine_playback.PlaybackUnavailableError),
    priority=CPUPriority.SYSTEM,
    max_retries=10,
    retry_backoff=5,
    retry_backoff_max=300,
)
def purge_playback_cache_task(file_uuid: str) -> dict[str, Any]:
    """End every playback session of ``file_uuid`` and delete its cached source and segments.

    Returns:
        ``{"status": "purged"}``, or ``{"status": "no_engine"}`` on a deployment without one.
    """
    if not engine_registered():
        return {"status": "no_engine"}
    engine_playback.purge_file(file_uuid)
    logger.info("Purged the engine's playback cache for file %s", file_uuid)
    return {"status": "purged"}
