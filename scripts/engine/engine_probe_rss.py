"""Host memory per in-flight engine job, sampled from ``/proc`` of the engine's container.

Used by ``engine_probes.py rss``. The engine runs in its own container but shares the host's
``/proc``; its host PID comes from ``docker inspect`` and the decoder child is any descendant of
that PID. Per sample, the job's memory is the engine's ``RssAnon`` above its idle baseline plus
the descendants' ``VmRSS``; the figure is the worst sample over ``--inflight``. The idle baseline
is the median ``RssAnon`` of the samples taken before any descendant exists (the decoder child
appears when a job starts), so the sampler must be started before the job.

``RssAnon`` and ``VmRSS`` are fields of ``/proc/<pid>/status`` (proc(5)); anonymous memory is
used because the spool mapping is file-backed and reclaimable.
"""

from __future__ import annotations

import argparse
import statistics
import subprocess
import time
from collections.abc import Callable
from pathlib import Path


class RssProbeError(Exception):
    """The sampling could not run or saw no job: ``engine_probes.py`` exits 2."""


_MAX_DURATION_S = 4 * 3600  # every wait is bounded
_KB = 1024.0


def read_status(proc_root: Path, pid: int) -> dict[str, int]:
    """``RssAnon``, ``VmRSS`` (kB) and ``PPid`` of one process; empty when it is gone."""
    try:
        text = (proc_root / str(pid) / 'status').read_text()
    except OSError:
        return {}
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, _, rest = line.partition(':')
        if key in ('RssAnon', 'VmRSS', 'PPid'):
            out[key] = int(rest.split()[0])
    return out


def descendants(proc_root: Path, pid: int) -> list[int]:
    """Every process whose ``PPid`` chain reaches ``pid``."""
    parents: dict[int, int] = {}
    for entry in proc_root.iterdir():
        if entry.name.isdigit():
            ppid = read_status(proc_root, int(entry.name)).get('PPid')
            if ppid is not None:
                parents[int(entry.name)] = ppid
    found: list[int] = []
    frontier = [pid]
    while frontier:
        children = [p for p, parent in parents.items() if parent in frontier and p not in found]
        found.extend(children)
        frontier = children
    return found


def sample(proc_root: Path, pid: int) -> tuple[int, int, int]:
    """``(engine RssAnon kB, descendants' VmRSS kB, descendant count)``."""
    anon = read_status(proc_root, pid).get('RssAnon')
    if anon is None:
        raise RssProbeError(f'process {pid} is gone: the engine container stopped during the probe')
    kids = descendants(proc_root, pid)
    return anon, sum(read_status(proc_root, k).get('VmRSS', 0) for k in kids), len(kids)


def per_job_mb(samples: list[tuple[int, int, int]], inflight: int) -> dict[str, float]:
    """Baseline, peaks and the worst per-job figure from the samples."""
    idle = [anon for anon, _, kids in samples if kids == 0]
    first_job = next((i for i, (_, _, kids) in enumerate(samples) if kids > 0), None)
    if first_job is None:
        raise RssProbeError('no decoder child appeared: no job ran while sampling')
    before = [anon for anon, _, _ in samples[:first_job]]
    if not before or not idle:
        raise RssProbeError('no idle sample before the first job: start the sampler before the job')
    baseline = statistics.median(before)
    worst = max(max(anon - baseline, 0) + child for anon, child, _ in samples[first_job:])
    return {
        'per_job_mb': worst / inflight / _KB,
        'baseline_anon_mb': baseline / _KB,
        'engine_anon_peak_mb': max(a for a, _, _ in samples) / _KB,
        'child_rss_peak_mb': max(c for _, c, _ in samples) / _KB,
    }


def engine_pid(container: str, run: Callable[[list[str]], str] | None = None) -> int:
    """Return the host PID of the engine container's main process.

    Args:
        container: Container name.
        run: Optional command runner, injected by tests.

    Raises:
        RssProbeError: If docker cannot inspect the container or it is not running.
    """
    cmd = ['docker', 'inspect', '-f', '{{.State.Pid}}', container]
    try:
        out = (
            run(cmd)
            if run
            else subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15).stdout
        )  # fmt: skip -- hand-aligned layout kept for readability
    except (OSError, subprocess.SubprocessError) as exc:
        raise RssProbeError(f'docker inspect {container} failed: {exc}') from exc
    pid = int(out.strip() or 0)
    if pid <= 0:
        raise RssProbeError(f'{container} is not running')
    return pid


def run(
    args: argparse.Namespace,
    proc_root: Path = Path('/proc'),
    sleep: Callable[[float], None] = time.sleep,
    pid: int | None = None,
) -> tuple[dict[str, float], int]:
    """Sample for ``args.duration`` seconds; returns the figures in MB and the sample count."""
    if not 0 < args.duration <= _MAX_DURATION_S or args.interval <= 0 or args.inflight < 1:
        raise RssProbeError(
            f'--duration in (0, {_MAX_DURATION_S}], --interval > 0, --inflight >= 1'
        )
    pid = pid or engine_pid(args.container)
    samples = []
    for _ in range(max(1, int(args.duration / args.interval))):
        samples.append(sample(proc_root, pid))
        sleep(args.interval)
    return per_job_mb(samples, args.inflight), len(samples)
