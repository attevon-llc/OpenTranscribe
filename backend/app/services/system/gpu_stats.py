"""GPU statistics for the admin panel, read from the engines' fleet registry records.

Each engine publishes the card it runs on (``gpu`` in its record, ``fleet.EngineGpu``); no Python
service opens NVML or runs ``nvidia-smi``. A value the board does not report is shown as
"not reported", never guessed. The one builder behind both the periodic ``system.update_gpu_stats``
task and the admin dashboard's direct read.
"""

import logging
from typing import Any

from app.engine_client import fleet
from app.services.system.stats_helpers import format_bytes

NOT_REPORTED = "not reported"
ENGINE_NOT_REPORTING = "Engine not reporting"

logger = logging.getLogger(__name__)


def _entry_for(record: fleet.EngineRecord) -> dict[str, Any]:
    """One panel entry for an engine: its card, or the CPU answer when it reports none."""
    gpu = record.gpu
    if gpu is None:
        return {
            "available": False,
            "engine": record.engine_id,
            "name": "No GPU Available",
            "memory_total": "N/A",
            "memory_used": "N/A",
            "memory_free": "N/A",
            "memory_percent": "N/A",
        }
    total, used = gpu.memory_total_bytes, gpu.memory_used_bytes
    free = percent = NOT_REPORTED
    if total is not None and used is not None:
        free = format_bytes(max(total - used, 0))
        percent = f"{used / total * 100:.1f}%" if total > 0 else NOT_REPORTED
    return {
        "available": True,
        "engine": record.engine_id,
        "device_id": gpu.index,
        "name": gpu.name,
        "memory_total": format_bytes(total) if total is not None else NOT_REPORTED,
        "memory_used": format_bytes(used) if used is not None else NOT_REPORTED,
        "memory_free": free,
        "memory_percent": percent,
        "utilization_percent": f"{gpu.utilization_percent}%"
        if gpu.utilization_percent is not None
        else NOT_REPORTED,
        "temperature_celsius": gpu.temperature_c,
    }


def gpu_stats_from_records(
    records: tuple[fleet.EngineRecord, ...] | list[fleet.EngineRecord],
) -> list[dict[str, Any]]:
    """One entry per engine, in engine order; with no engine, one entry saying so."""
    if not records:
        return [
            {
                "available": False,
                "name": ENGINE_NOT_REPORTING,
                "memory_total": "N/A",
                "memory_used": "N/A",
                "memory_free": "N/A",
                "memory_percent": "N/A",
            }
        ]
    return [_entry_for(record) for record in records]


def collect_gpu_stats() -> list[dict[str, Any]]:
    """The panel's entries from the live registry (an unreadable registry reads as no engine)."""
    from app.core.redis import get_request_redis

    try:
        records = fleet.read_registry(get_request_redis())
    except fleet.RegistryUnavailableError:
        logger.warning("GPU stats: the engine registry could not be read", exc_info=True)
        records = ()
    return gpu_stats_from_records(records)
