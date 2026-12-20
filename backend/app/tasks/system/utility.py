"""Utility tasks for maintenance and system health.

This module contains general utility tasks. Recovery-specific tasks
have been moved to app.tasks.jobs.recovery for better organization.
"""

import contextlib
import json
import logging
from typing import Any

from redis.exceptions import RedisError

from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.core.redis import get_redis
from app.core.task_policy import OneShotTask
from app.services.system.gpu_stats import cache_ttl_s
from app.services.system.gpu_stats import collect_gpu_stats

logger = logging.getLogger(__name__)


@celery_app.task(
    name="system.update_gpu_stats", base=OneShotTask, bind=True, priority=CPUPriority.SYSTEM
)
def update_gpu_stats(self: Any) -> list[dict[str, Any]]:
    """Periodic task to update GPU statistics in Redis.

    Runs on the cpu worker so it fires independently of long-running transcription tasks. It holds
    no GPU: the numbers are the engines' own, read from the fleet registry
    (:func:`collect_gpu_stats`), one entry per engine naming its card.

    Stores a JSON array in Redis key "gpu_stats" and broadcasts it via WebSocket
    so the frontend can cycle through all active GPUs.

    Returns:
        List of GPU stat dicts (one per active device).
    """
    try:
        gpu_stats_list = collect_gpu_stats()

        # Store array in Redis (10-min TTL while every card reports; a short one otherwise)
        redis_client = celery_app.backend.client
        redis_client.setex("gpu_stats", cache_ttl_s(gpu_stats_list), json.dumps(gpu_stats_list))

        # Broadcast array to connected administrator WebSocket clients only
        try:
            get_redis().publish(
                "websocket_notifications",
                json.dumps(
                    {
                        "type": "gpu_stats_update",
                        "broadcast": True,
                        "admin_only": True,
                        "data": gpu_stats_list,
                    }
                ),
            )
            logger.debug(f"Broadcast GPU stats for {len(gpu_stats_list)} device(s)")
        except RedisError as broadcast_err:
            logger.warning(f"Failed to broadcast GPU stats: {broadcast_err}", exc_info=True)

        logger.debug(f"Updated GPU stats in Redis: {gpu_stats_list}")
        return gpu_stats_list

    except Exception as e:
        logger.exception("Error updating GPU stats")
        fallback = [
            {
                "available": False,
                "device_id": 0,
                "name": "Error",
                "memory_total": "Unknown",
                "memory_used": "Unknown",
                "memory_free": "Unknown",
                "memory_percent": "Unknown",
                "error": str(e),
            }
        ]
        with contextlib.suppress(Exception):
            celery_app.backend.client.setex("gpu_stats", 600, json.dumps(fallback))
        return fallback


# All recovery tasks have been moved to app.tasks.jobs.recovery
