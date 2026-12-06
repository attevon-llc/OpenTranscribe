"""Queue the removal of a file's playback cache from the engine.

Called wherever a file's media must stop being reachable: delete and account purge
(``file_cleanup_service``), takedown (``takedown_service``) and an audio-track change
(``api/endpoints/files/audio_track``). The erasure receipt needs no new location: the cache is
ephemeral, bounded by TTL and wiped at engine start, and this purge ends it earlier.
"""

from __future__ import annotations

import logging

from kombu.exceptions import KombuError

from app.core.celery import celery_app

logger = logging.getLogger(__name__)

TASK_NAME = "media.purge_playback_cache"


def queue_purge(file_uuid: str) -> None:
    """Dispatch ``media.purge_playback_cache``. Never raises: a broker outage must not fail a delete.

    A dispatch that fails is logged at ERROR with the file uuid: the engine's cache then lives until
    its idle TTL or its next start, and the per-request database check has already closed the URLs.
    """
    try:
        # By name: services never import tasks (import-linter). retry=False: a delete must not wait
        # on broker connection retries (Celery docs, Celery.send_task / apply_async).
        celery_app.send_task(TASK_NAME, args=[file_uuid], retry=False)
    except (KombuError, OSError):
        logger.error(
            "Could not queue the playback cache purge for file %s", file_uuid, exc_info=True
        )
