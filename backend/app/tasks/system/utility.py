"""
Utility tasks for maintenance and system health.

This module contains general utility tasks. Recovery-specific tasks
have been moved to app.tasks.jobs.recovery for better organization.
"""

import contextlib
import json
import logging
from typing import Any

from redis.exceptions import RedisError

from app.core.celery import celery_app
from app.core.env import env_str
from app.core.queues import CPUPriority
from app.core.redis import get_redis
from app.core.task_policy import OneShotTask
from app.services.system.gpu_stats import engine_gpu_device_id
from app.services.system.gpu_stats import query_gpu_stats

logger = logging.getLogger(__name__)

#: The engines of deploy/compose/docker-compose.engine-scale.yml, in card order (scripts/lib/engine-scale.sh).
ENGINE_NAMES = ("ot-engine", "ot-engine-b", "ot-engine-c", "ot-engine-d")


def engine_cards() -> list[int]:
    """The host GPU indexes the stack's engines run on, first engine first, de-duplicated.

    ``ENGINE_GPU_CARDS`` is set on this worker by deploy/compose/docker-compose.gpu.yml (the one engine's card)
    and, with --gpu-scale, deploy/compose/docker-compose.engine-scale.yml (every engine's card, in engine
    order). Without it (no GPU overlay) or with a value that is not a list of card indexes
    (logged), the one engine's configured card (:func:`engine_gpu_device_id`:
    ``ENGINE_GPU_DEVICE_ID``, else ``GPU_DEVICE_ID``).
    """
    raw = env_str("ENGINE_GPU_CARDS").strip()
    cards: list[int] = []
    for item in (part.strip() for part in raw.split(",")):
        if not item:
            continue
        if not item.isdigit():
            logger.warning(
                "ENGINE_GPU_CARDS=%r is not a list of GPU indexes; reporting the engine card", raw
            )
            return [engine_gpu_device_id()]
        if int(item) not in cards:
            cards.append(int(item))
    return cards or [engine_gpu_device_id()]


@celery_app.task(
    name="system.update_gpu_stats", base=OneShotTask, bind=True, priority=CPUPriority.SYSTEM
)
def update_gpu_stats(self: Any) -> list[dict[str, Any]]:
    """Periodic task to update GPU statistics in Redis.

    Runs on the cpu worker (its utility-only GPU reservation exists for nvidia-smi) so it
    fires independently of long-running GPU transcription tasks that hold the gpu queue at concurrency=1.

    Collects stats for every card an engine runs on (:func:`engine_cards`): one card, or with
    ``--gpu-scale`` one per engine, in engine order, each entry naming its engine.

    Stores a JSON array in Redis key "gpu_stats" and broadcasts it via WebSocket
    so the frontend can cycle through all active GPUs.

    Returns:
        List of GPU stat dicts (one per active device).
    """
    try:
        device_ids = engine_cards()

        gpu_stats_list = []
        for device_id, engine in zip(device_ids, ENGINE_NAMES, strict=False):
            stats = query_gpu_stats(device_id)
            if stats:
                gpu_stats_list.append({**stats, "engine": engine})

        if not gpu_stats_list:
            gpu_stats_list = [
                {
                    "available": False,
                    "device_id": device_ids[0] if device_ids else 0,
                    "name": "No GPU Available",
                    "memory_total": "N/A",
                    "memory_used": "N/A",
                    "memory_free": "N/A",
                    "memory_percent": "N/A",
                }
            ]

        # Store array in Redis (10-min TTL; beat runs every 5 min)
        redis_client = celery_app.backend.client
        redis_client.setex("gpu_stats", 600, json.dumps(gpu_stats_list))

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

        # Clear debounce lock (best-effort, non-critical)
        with contextlib.suppress(Exception):
            redis_client.delete("gpu_stats_pending")

        logger.debug(f"Updated GPU stats in Redis: {gpu_stats_list}")
        return gpu_stats_list

    # There is no `except FileNotFoundError` arm: `query_gpu_stats` catches
    # Exception one frame down, so it was unreachable (issue #458). It also reported
    # `device_id: 0` where the live path reports `device_ids[0]`, so it documented
    # behaviour the product does not have — and its log line is exactly what an
    # operator would grep for after a failure and never find.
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
