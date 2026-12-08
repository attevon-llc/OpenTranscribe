"""GPU statistics read from nvidia-smi (memory reported as N/A on unified-memory boards).

The one parser behind both the periodic ``system.update_gpu_stats`` task and the admin
dashboard's direct read.
"""

import logging
import subprocess
from subprocess import SubprocessError

from app.core.config import settings
from app.core.env import env_int
from app.core.env import env_is_set
from app.utils.stats_helpers import format_bytes

logger = logging.getLogger(__name__)


def engine_gpu_device_id() -> int:
    """The card the engine runs on: ``ENGINE_GPU_DEVICE_ID``, else ``GPU_DEVICE_ID``.

    The engine is the only service that loads models, so its card is the one the admin GPU panel
    describes (``opentr.sh`` exports the same fallback to the engine overlay).
    """
    if env_is_set("ENGINE_GPU_DEVICE_ID"):
        return env_int("ENGINE_GPU_DEVICE_ID", int(settings.GPU_DEVICE_ID), minimum=0)
    return int(settings.GPU_DEVICE_ID)


def _safe_float(value: str | None) -> float | None:
    """Parse a numeric string to float, returning None for non-numeric values.

    Handles nvidia-smi reporting '[N/A]' or 'N/A' on systems with unified
    memory (e.g. NVIDIA DGX Spark / Blackwell GB10).

    Args:
        value: String to parse, or None.

    Returns:
        Parsed float, or None if the value is not a valid number.
    """
    if value is None:
        return None
    value = value.strip()
    if not value or value.upper() in ("[N/A]", "N/A", "N/A%"):
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def query_gpu_stats(device_id: int, *, timeout: float | None = 5) -> dict | None:
    """Query GPU stats for one device, with unified-memory fallback.

    Reads nvidia-smi. When memory values come back as '[N/A]' (unified memory systems like
    DGX Spark), the memory fields say so.

    Args:
        device_id: NVIDIA device index to query.
        timeout: Seconds to wait for nvidia-smi before giving up.

    Returns:
        Dict of GPU stats, or None if the query fails.
    """
    try:
        result = subprocess.run(  # noqa: S603 - argv list, no shell  # nosec B603 B607
            [  # noqa: S607 - tool resolved from PATH inside the image
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,memory.free,"
                "utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
                f"--id={device_id}",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )
        parts = result.stdout.strip().split(", ")
        gpu_name = parts[0]
        memory_used_mib = _safe_float(parts[1])
        memory_total_mib = _safe_float(parts[2])
        memory_free_mib = _safe_float(parts[3])
        # int(float(...)), never int(raw) — issue #458. `_safe_float` was used as the
        # GUARD while `int()` took the raw string, so nvidia-smi emitting "37.5" (which
        # it does on some driver/board combinations) passed the guard and then raised
        # ValueError inside int(). That was swallowed by the broad except below and the
        # task reported "No GPU Available" for a perfectly healthy GPU.
        _utilization = _safe_float(parts[4]) if len(parts) > 4 else None
        utilization_percent = int(_utilization) if _utilization is not None else None
        _temperature = _safe_float(parts[5]) if len(parts) > 5 else None
        temperature_celsius = int(_temperature) if _temperature is not None else None

        memory_source = "nvidia-smi"

        # nvidia-smi reports N/A for memory on unified-memory boards (DGX Spark): report what
        # it does give.
        if memory_total_mib is None or memory_used_mib is None:
            return {
                "available": True,
                "device_id": device_id,
                "name": gpu_name,
                "memory_total": "N/A (unified memory)",
                "memory_used": "N/A",
                "memory_free": "N/A",
                "memory_percent": "N/A",
                "utilization_percent": f"{utilization_percent}%"
                if utilization_percent is not None
                else "N/A",
                "temperature_celsius": temperature_celsius,
                "memory_source": "unavailable",
                "memory_note": "Unified memory system: nvidia-smi reports no memory figures",
            }
        else:
            memory_used = memory_used_mib * 1024 * 1024
            memory_total = memory_total_mib * 1024 * 1024
            memory_free = (
                memory_free_mib * 1024 * 1024
                if memory_free_mib is not None
                else memory_total - memory_used
            )

        memory_percent = (memory_used / memory_total * 100) if memory_total > 0 else 0

        return {
            "available": True,
            "device_id": device_id,
            "name": gpu_name,
            "memory_total": format_bytes(memory_total),
            "memory_used": format_bytes(memory_used),
            "memory_free": format_bytes(memory_free),
            "memory_percent": f"{memory_percent:.1f}%",
            "utilization_percent": f"{utilization_percent}%"
            if utilization_percent is not None
            else "N/A",
            "temperature_celsius": temperature_celsius,
            "memory_source": memory_source,
        }
    except (SubprocessError, OSError, IndexError, ValueError) as e:
        logger.warning(f"nvidia-smi query for device {device_id} failed: {e}", exc_info=True)
        return None
