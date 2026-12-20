"""GPU statistics for the admin panel, read from the engines' fleet registry records.

Each engine publishes the card it runs on (``gpu`` in its record, ``fleet.EngineGpu``); no Python
service opens NVML or runs ``nvidia-smi``. A value the board does not report is
``None``, never guessed. The one builder behind both the periodic ``system.update_gpu_stats``
task and the admin dashboard's direct read.
"""

import logging
from typing import Any

from app.engine_client import fleet
from app.services.system.stats_helpers import format_bytes

SHORT_TTL_S = 15
FULL_TTL_S = 600
CPU_FAMILY = "cpu"

logger = logging.getLogger(__name__)


def _entry_for(record: fleet.EngineRecord) -> dict[str, Any]:
    """One panel entry for an engine.

    ``status`` is a code the frontend translates (``ok``, ``no_gpu``, ``waiting``); a value the board
    does not report is ``None``, never English text. ``engine`` is the host name (``live_name``): the
    record's own ``engine_id`` is a fresh uuid per process.
    """
    gpu = record.gpu
    if gpu is None:
        if record.family == CPU_FAMILY:
            return {"available": False, "status": "no_gpu", "engine": record.live_name}
        # A GPU engine publishes its card on its first sample; until then it is not a CPU engine.
        return {
            "available": False,
            "loading": True,
            "status": "waiting",
            "engine": record.live_name,
        }
    total, used = gpu.memory_total_bytes, gpu.memory_used_bytes
    free = percent = None
    if total is not None and used is not None:
        free = format_bytes(max(total - used, 0))
        percent = f"{used / total * 100:.1f}%" if total > 0 else None
    return {
        "available": True,
        "status": "ok",
        "engine": record.live_name,
        "device_id": gpu.index,
        "name": gpu.name,
        "memory_total": format_bytes(total) if total is not None else None,
        "memory_used": format_bytes(used) if used is not None else None,
        "memory_free": free,
        "memory_percent": percent,
        "utilization_percent": f"{gpu.utilization_percent}%"
        if gpu.utilization_percent is not None
        else None,
        "temperature_celsius": gpu.temperature_c,
    }


def gpu_stats_from_records(
    records: tuple[fleet.EngineRecord, ...] | list[fleet.EngineRecord],
) -> list[dict[str, Any]]:
    """One entry per engine, ordered by host name; with no engine, one entry saying so."""
    if not records:
        return [{"available": False, "status": "engine_not_reporting"}]
    return [_entry_for(record) for record in sorted(records, key=lambda r: r.live_name)]


def cache_ttl_s(entries: list[dict[str, Any]]) -> int:
    """How long the list may be cached: an entry that is not available is re-read soon."""
    return FULL_TTL_S if all(e.get("available") is True for e in entries) else SHORT_TTL_S


def collect_gpu_stats() -> list[dict[str, Any]]:
    """The panel's entries from the live registry (an unreadable registry reads as no engine)."""
    from app.core.redis import get_request_redis

    try:
        records = fleet.read_registry(get_request_redis())
    except fleet.RegistryUnavailableError:
        logger.warning("GPU stats: the engine registry could not be read", exc_info=True)
        records = ()
    return gpu_stats_from_records(records)
