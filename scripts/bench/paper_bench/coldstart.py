"""Cold start (plan section 5.5): time from a stopped engine or worker to a ready one.

One round: stop the container (``docker stop``, SIGTERM then the grace period, never a kill), drop its
model files from the page cache, optionally empty the CUDA kernel cache, start it again and time
until Docker reports it healthy. Page cache eviction is ``posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED)``
per file (``posix_fadvise(2)``): it needs no root and drops clean pages only; dropping the whole OS
cache needs root and is not done (the paper says so). The CUDA kernel cache is the JIT cache the engine
keeps on its models volume (``CUDA_CACHE_PATH=/models/engine/cuda-cache``, deploy/compose/docker-compose.engine-gpu.yml).
The time to the first transcript is the wall of one ES2004a upload measured by the next step.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

READY_TIMEOUT_S = 900
POLL_S = 2.0
KERNEL_CACHE_DIR = 'cuda-cache'
STOP_GRACE_S = 120


class ColdStartError(RuntimeError):
    """A round that could not complete; the message says which part."""


def evict_page_cache(root: Path) -> int:
    """Ask the kernel to drop the clean cached pages of every file under ``root``; returns the count."""
    count = 0
    for path in sorted(p for p in root.rglob('*') if p.is_file()):
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            continue
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            count += 1
        finally:
            os.close(fd)
    return count


def wipe_kernel_cache(models_dir: Path) -> bool:
    """Empty the engine's CUDA kernel cache (only ``<models>/cuda-cache``, nothing else)."""
    target = models_dir / KERNEL_CACHE_DIR
    if not target.is_dir():
        return False
    shutil.rmtree(target)
    target.mkdir()
    return True


def _docker(args: list[str], run: Callable[..., Any], timeout: int = 180) -> str:
    done = run(['docker', *args], capture_output=True, text=True, timeout=timeout, check=True)
    return str(done.stdout).strip()


def wait_ready(
    container: str,
    run: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    timeout_s: float = READY_TIMEOUT_S,
) -> float:
    """Seconds until the container is healthy (running, when it has no health check)."""
    start = clock()
    while clock() - start < timeout_s:
        state = _docker(
            [
                'inspect',
                '-f',
                '{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{end}}',
                container,
            ],
            run,
            60,
        ).split()
        if state[:1] == ['true'] and (len(state) == 1 or state[1] == 'healthy'):
            return clock() - start
        sleep(POLL_S)
    raise ColdStartError(f'{container} not healthy after {timeout_s:.0f} s')


def engine_round(
    container: str,
    models_dir: Path,
    *,
    wipe_kernels: bool,
    run: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Stop the engine, make its files cold, start it, time until healthy."""
    _docker(['stop', '-t', str(STOP_GRACE_S), container], run, STOP_GRACE_S + 60)
    wiped = wipe_kernel_cache(models_dir) if wipe_kernels else False
    evicted = evict_page_cache(models_dir)
    _docker(['start', container], run)
    ready = wait_ready(container, run, clock, sleep)
    return {
        'kind': 'engine',
        'kernel_cache': 'cold' if wiped else 'warm',
        'files_evicted': evicted,
        'ready_s': round(ready, 3),
    }


def worker_restart_command(fresh_name: str) -> list[str]:
    """``opentr.sh`` restarts only the GPU worker of a fresh stack (the sidecar stays warm)."""
    return ['./opentr.sh', 'restart-backend', '--fresh', fresh_name, '--only', 'celery-worker']


def worker_round(
    fresh_name: str,
    cwd: Path,
    container: str,
    models_dir: Path,
    *,
    run: Callable[..., Any] = subprocess.run,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Make the worker's model cache cold, restart it with ``opentr.sh``, time until it is ready."""
    evicted = evict_page_cache(models_dir)
    began = clock()
    run(
        worker_restart_command(fresh_name),
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=900,
        check=True,
    )
    wait_ready(container, run, clock, sleep)
    return {'kind': 'worker', 'files_evicted': evicted, 'ready_s': round(clock() - began, 3)}


def summarize(rounds: list[dict[str, Any]]) -> dict[str, Any]:
    """Per kernel-cache state: the rounds' ready and first-transcript seconds, and their medians."""
    from statistics import median

    out: dict[str, Any] = {'schema': 'ot-paper-coldstart/v1', 'groups': {}}
    for state in sorted({r.get('kernel_cache', 'n/a') for r in rounds}):
        group = [r for r in rounds if r.get('kernel_cache', 'n/a') == state]
        ready = [r['ready_s'] for r in group]
        first = [r['first_transcript_s'] for r in group if r.get('first_transcript_s') is not None]
        out['groups'][state] = {
            'rounds': group,
            'ready_s_median': median(ready),
            'first_transcript_s_median': median(first) if first else None,
        }
    return out


def read_first_transcript_s(metrics_path: Path) -> float | None:
    """Wall seconds of the one file of a benchmark pass (``None`` when it did not complete)."""
    metrics = json.loads(metrics_path.read_text(encoding='utf-8'))
    files = [f for f in metrics.get('files', []) if f.get('status') == 'completed']
    return float(files[0]['wall_elapsed_s']) if files else None
