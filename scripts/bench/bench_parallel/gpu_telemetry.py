"""Per-process VRAM, power, clocks, throttle reasons and cgroup CPU, sampled for the paper run.

The card and its processes are read through the documented ``nvidia-smi`` query interface
(``--query-gpu`` / ``--query-compute-apps``, ``nvidia-smi --help-query-gpu``); the sampling period is
the cost of two calls (about 0.2-0.4 s), not 100 ms. Energy comes from the device's cumulative
counter, ``nvmlDeviceGetTotalEnergyConsumption`` (``nvidia-ml-py``, owner decision O-7; NVML
reference, "Device Queries"), which is exact across a window whatever the sampling period; where the
package or the counter is missing, ``energy_method`` says ``sampled-power-trapezoid`` instead. Container CPU comes from the cgroup v2 ``cpu.stat``
``usage_usec`` counter (exact, unlike ``docker stats``;
https://docs.kernel.org/admin-guide/cgroup-v2.html).

``GpuTelemetrySampler`` records the PCI bus id it sampled, so a series is never read without the card
it came from (issue #719: an index means different cards with and without
``CUDA_DEVICE_ORDER=PCI_BUS_ID``).
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

GPU_FIELDS = (
    'pci.bus_id',
    'memory.used',
    'utilization.gpu',
    'temperature.gpu',
    'power.draw.instant',
    'clocks.sm',
    'clocks.mem',
    'clocks_throttle_reasons.active',
)
APP_FIELDS = ('pid', 'used_memory', 'gpu_bus_id', 'process_name')
#: NVML clocks-event-reason bits (nvml.h ``nvmlClocksEventReason*``) that mean the clocks were cut.
THROTTLE_BITS = {
    0x4: 'sw_power_cap',
    0x8: 'hw_slowdown',
    0x20: 'sw_thermal_slowdown',
    0x40: 'hw_thermal_slowdown',
    0x80: 'hw_power_brake_slowdown',
}
CGROUP_ROOT = Path('/sys/fs/cgroup/system.slice')
_CMD_TIMEOUT_S = 10


@dataclass(frozen=True, slots=True)
class ProcessMemory:
    """One process using the card, as ``--query-compute-apps`` reports it."""

    pid: int
    used_mib: int
    pci_bus_id: str
    name: str


@dataclass(frozen=True, slots=True)
class GpuReading:
    """One ``--query-gpu`` reading of the card; unfillable cells are ``None``."""

    pci_bus_id: str
    used_mib: int
    util_pct: int | None
    temp_c: float | None
    power_w: float | None
    sm_mhz: int | None
    mem_mhz: int | None
    throttle_mask: int


@dataclass(slots=True)
class TelemetrySample:
    """One sampling instant: the card, its processes, the host load and container CPU counters."""

    timestamp: float
    gpu: GpuReading
    processes: list[ProcessMemory]
    load1: float | None
    cgroup_cpu_usec: dict[str, int] = field(default_factory=dict)
    #: ``nvmlDeviceGetTotalEnergyConsumption``: millijoules since the driver was loaded.
    energy_mj: int | None = None

    @property
    def process_used_mib(self) -> int:
        """Sum of the per-process VRAM of this instant, MiB."""
        return sum(p.used_mib for p in self.processes)


def _cell(text: str) -> str:
    """First word of an nvidia-smi cell; ``[N/A]``, ``[Requested functionality...]`` etc. stay words."""
    words = text.strip().split()
    return words[0] if words else ''


def _float(text: str) -> float | None:
    try:
        return float(_cell(text))
    except ValueError:
        return None


def _int(text: str) -> int | None:
    try:
        return int(_cell(text))
    except ValueError:
        return None


def parse_gpu_line(line: str) -> GpuReading:
    """One ``--query-gpu=GPU_FIELDS --format=csv,noheader,nounits`` line."""
    cells = [c.strip() for c in line.strip().split(',')]
    if len(cells) != len(GPU_FIELDS):
        raise ValueError(f'expected {len(GPU_FIELDS)} cells, got {len(cells)}: {line!r}')
    mask = int(cells[7], 16) if cells[7].lower().startswith('0x') else 0
    return GpuReading(
        pci_bus_id=cells[0],
        used_mib=int(cells[1]),
        util_pct=_int(cells[2]),
        temp_c=_float(cells[3]),
        power_w=_float(cells[4]),
        sm_mhz=_int(cells[5]),
        mem_mhz=_int(cells[6]),
        throttle_mask=mask,
    )


def parse_apps(text: str, pci_bus_id: str) -> list[ProcessMemory]:
    """``--query-compute-apps=APP_FIELDS --format=csv,noheader,nounits`` rows on ``pci_bus_id`` only."""
    out: list[ProcessMemory] = []
    for line in text.strip().splitlines():
        cells = [c.strip() for c in line.split(',', 3)]
        if len(cells) != len(APP_FIELDS) or cells[2].lower() != pci_bus_id.lower():
            continue
        used = _int(cells[1])
        if used is None:
            continue
        out.append(ProcessMemory(int(cells[0]), used, cells[2], cells[3]))
    return out


def throttle_flags(mask: int) -> list[str]:
    """Names of the clock-cutting reasons set in an NVML clocks-event-reason mask."""
    return [name for bit, name in THROTTLE_BITS.items() if mask & bit]


def container_cgroup_dir(container_id: str) -> Path:
    """The cgroup v2 directory of a container's systemd scope."""
    return CGROUP_ROOT / f'docker-{container_id}.scope'


def read_cpu_usec(container_id: str) -> int | None:
    """``usage_usec`` of a container's cgroup, ``None`` when the cgroup path does not exist."""
    try:
        for line in (container_cgroup_dir(container_id) / 'cpu.stat').read_text().splitlines():
            key, _, value = line.partition(' ')
            if key == 'usage_usec':
                return int(value)
    except (OSError, ValueError):
        return None
    return None


def read_memory_peak_bytes(container_id: str) -> int | None:
    """``memory.peak`` (high-water mark since the cgroup was created), ``None`` if unreadable."""
    try:
        return int((container_cgroup_dir(container_id) / 'memory.peak').read_text())
    except (OSError, ValueError):
        return None


def _run(cmd: list[str]) -> str:
    return subprocess.run(
        cmd, capture_output=True, text=True, check=True, timeout=_CMD_TIMEOUT_S
    ).stdout


def container_ids(names: list[str]) -> dict[str, str]:
    """``{name: full container id}`` for running containers; a name docker cannot resolve is absent."""
    ids: dict[str, str] = {}
    for name in names:
        try:
            ids[name] = _run(['docker', 'inspect', '-f', '{{.Id}}', name]).strip()
        except (OSError, subprocess.SubprocessError):
            logger.warning('container %s not found for cgroup sampling', name)
    return ids


def _open_nvml(gpu_index: int, nvml: Any) -> tuple[Any, Any]:
    """``(module, handle)`` of the card when NVML answers and has the energy counter, else ``(None, None)``."""
    module = nvml
    if module is None:
        try:
            import pynvml

            module = pynvml
        except ImportError:
            logger.info('nvidia-ml-py is not installed; energy falls back to sampled power')
            return None, None
    try:
        module.nvmlInit()
        handle = module.nvmlDeviceGetHandleByIndex(gpu_index)
        module.nvmlDeviceGetTotalEnergyConsumption(handle)
    except module.NVMLError:
        logger.info('NVML has no energy counter for this card; energy falls back to sampled power')
        return None, None
    return module, handle


def read_load1() -> float | None:
    """The 1-minute load average, ``None`` when ``/proc/loadavg`` cannot be read."""
    try:
        return float(Path('/proc/loadavg').read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


class GpuTelemetrySampler:
    """Background thread sampling one card (by nvidia-smi index) as fast as the queries return."""

    def __init__(
        self,
        gpu_index: int,
        containers: list[str] | None = None,
        min_period_s: float = 0.2,
        nvml: Any = None,
    ):
        """Sample card ``gpu_index`` and the cgroups of ``containers``, at most every ``min_period_s``.

        ``nvml`` is the ``pynvml`` module (injected by tests); by default it is imported and left
        unused when the package, the driver or the energy counter is not there.
        """
        self.gpu_index = gpu_index
        self._nvml, self._nvml_handle = _open_nvml(gpu_index, nvml)
        self.min_period_s = min_period_s
        self.container_ids = container_ids(containers or [])
        self.samples: list[TelemetrySample] = []
        self.pci_bus_id: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the sampling thread."""
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the sampling thread and wait for it (bounded)."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=_CMD_TIMEOUT_S * 2)

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            sample = self.sample_once()
            if sample:
                self.samples.append(sample)
            self._stop.wait(max(0.0, self.min_period_s - (time.time() - started)))

    def sample_once(self) -> TelemetrySample | None:
        """One sample now, or ``None`` when nvidia-smi fails (a gap, never a wrong value)."""
        try:
            gpu = parse_gpu_line(
                _run(
                    [
                        'nvidia-smi',
                        f'--id={self.gpu_index}',
                        f'--query-gpu={",".join(GPU_FIELDS)}',
                        '--format=csv,noheader,nounits',
                    ]
                )
            )
            apps = parse_apps(
                _run(
                    [
                        'nvidia-smi',
                        f'--query-compute-apps={",".join(APP_FIELDS)}',
                        '--format=csv,noheader,nounits',
                    ]
                ),
                gpu.pci_bus_id,
            )
        except (OSError, subprocess.SubprocessError, ValueError):
            logger.warning('GPU telemetry sample failed', exc_info=True)
            return None
        self.pci_bus_id = gpu.pci_bus_id
        cpu = {
            n: v for n, cid in self.container_ids.items() if (v := read_cpu_usec(cid)) is not None
        }
        return TelemetrySample(time.time(), gpu, apps, read_load1(), cpu, self._read_energy_mj())

    def _read_energy_mj(self) -> int | None:
        if self._nvml is None:
            return None
        try:
            return int(self._nvml.nvmlDeviceGetTotalEnergyConsumption(self._nvml_handle))
        except self._nvml.NVMLError:
            return None

    def memory_peaks_mib(self) -> dict[str, float]:
        """``memory.peak`` per container, MiB (the high-water mark since the container started)."""
        out: dict[str, float] = {}
        for name, cid in self.container_ids.items():
            peak = read_memory_peak_bytes(cid)
            if peak is not None:
                out[name] = round(peak / 2**20, 1)
        return out


def summarize_window(
    samples: list[TelemetrySample], start: float, end: float, idle_power_w: float | None = None
) -> dict[str, object]:
    """Telemetry of ``[start, end]``: peaks, mean utilisation, sampled energy, CPU seconds, flags.

    Energy is the trapezoid of ``power.draw.instant`` over the window (``energy_incremental_j``
    subtracts ``idle_power_w`` x wall); it is device-level and valid only when nothing else ran on
    the card. CPU seconds per container are the cgroup counter's change across the window.
    """
    inside = [s for s in samples if start <= s.timestamp <= end]
    if not inside:
        return {'n_samples': 0}
    powered = [(s.timestamp, s.gpu.power_w) for s in inside if s.gpu.power_w is not None]
    counted = [s.energy_mj for s in inside if s.energy_mj is not None]
    if len(counted) >= 2:
        energy, method = (counted[-1] - counted[0]) / 1000, 'nvml-total-energy-counter'
    else:
        energy = sum(
            (t1 - t0) * (p0 + p1) / 2
            for (t0, p0), (t1, p1) in zip(powered, powered[1:], strict=False)
        )
        method = 'sampled-power-trapezoid'
    has_energy = len(counted) >= 2 or bool(powered)
    wall = end - start
    flags = sorted({f for s in inside for f in throttle_flags(s.gpu.throttle_mask)})
    utils = [s.gpu.util_pct for s in inside if s.gpu.util_pct is not None]
    loads = [s.load1 for s in inside if s.load1 is not None]
    cpu_s: dict[str, float] = {}
    for name in inside[0].cgroup_cpu_usec:
        first, last = inside[0].cgroup_cpu_usec.get(name), inside[-1].cgroup_cpu_usec.get(name)
        if first is not None and last is not None:
            cpu_s[name] = round((last - first) / 1e6, 3)
    return {
        'n_samples': len(inside),
        'pci_bus_id': inside[0].gpu.pci_bus_id,
        'peak_vram_process_mib': max(s.process_used_mib for s in inside),
        'peak_vram_device_mib': max(s.gpu.used_mib for s in inside),
        'gpu_util_mean': round(sum(utils) / len(utils), 2) if utils else None,
        'energy_j': round(energy, 3) if has_energy else None,
        'energy_incremental_j': (
            round(energy - idle_power_w * wall, 3)
            if has_energy and idle_power_w is not None
            else None
        ),
        'energy_method': method,
        'cpu_s': cpu_s,
        'throttle_flags': flags,
        'load1_max': max(loads) if loads else None,
        'gpu_temp_max_c': max(
            (s.gpu.temp_c for s in inside if s.gpu.temp_c is not None), default=None
        ),
    }
