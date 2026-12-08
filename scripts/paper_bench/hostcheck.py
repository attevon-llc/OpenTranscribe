"""Pre-window checks and the optional shared host lock files (plan sections 5.1 and 5.2).

``evaluate`` is pure (observed values and a ruleset in, verdict out), so it is unit-tested with
synthetic readings; ``observe`` reads the real host. Timing sessions need a quiet host (the plan's
exclusive-window rules); accuracy legs only need the host rules for shared jobs (1-minute load at most
40, no forbidden GPU).

On a host shared with other heavy work, ``HOST_COORD_DIR`` names the directory every job agrees on
(``heavy.lock``, ``heavy.lock.owner``, ``overlap.owner``). Unset, nothing is written or read there.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from bench_parallel import gpu_telemetry as gt
from bench_parallel.gpu_policy import forbidden_gpus_from_env

HOST_COORD_ENV = 'HOST_COORD_DIR'
PROJECT = 'opentranscribe'


def coord_file(name: str) -> Path | None:
    """``name`` inside ``$HOST_COORD_DIR``, or None when no shared host lock is configured."""
    root = os.environ.get(HOST_COORD_ENV, '').strip()
    return Path(root).expanduser() / name if root else None


@dataclass(frozen=True, slots=True)
class Rules:
    """Limits a kind of leg must satisfy before it starts."""

    max_load1: float
    max_gpu_temp_c: float | None
    allow_foreign_gpu_processes: bool
    forbid_throttle_at_idle: bool


TIMING = Rules(
    max_load1=8.0,
    max_gpu_temp_c=50.0,
    allow_foreign_gpu_processes=False,
    forbid_throttle_at_idle=True,
)
SHARED = Rules(
    max_load1=40.0,
    max_gpu_temp_c=None,
    allow_foreign_gpu_processes=True,
    forbid_throttle_at_idle=False,
)


@dataclass(frozen=True, slots=True)
class Observation:
    """What the host looked like when it was read."""

    load1: float | None
    gpu_temp_c: float | None
    gpu_processes: int
    throttle_flags: tuple[str, ...]
    gpu_index: int


@dataclass(slots=True)
class Verdict:
    """``ok`` only when no rule failed; ``problems`` names each one that did."""

    ok: bool
    problems: list[str] = field(default_factory=list)


def evaluate(
    obs: Observation, rules: Rules, forbidden_gpus: frozenset[int] | None = None
) -> Verdict:
    """Every rule that fails is named; ``ok`` only when none does."""
    problems: list[str] = []
    if forbidden_gpus is None:
        forbidden_gpus = forbidden_gpus_from_env(os.environ)
    if obs.gpu_index in forbidden_gpus:
        problems.append(f'GPU {obs.gpu_index} is forbidden for this project')
    if obs.load1 is None or obs.load1 > rules.max_load1:
        problems.append(f'1-minute load {obs.load1} exceeds {rules.max_load1}')
    if rules.max_gpu_temp_c is not None and (
        obs.gpu_temp_c is None or obs.gpu_temp_c > rules.max_gpu_temp_c
    ):
        problems.append(f'GPU temperature {obs.gpu_temp_c} exceeds {rules.max_gpu_temp_c}')
    if not rules.allow_foreign_gpu_processes and obs.gpu_processes:
        problems.append(f'{obs.gpu_processes} compute process(es) already on the card')
    if rules.forbid_throttle_at_idle and obs.throttle_flags:
        problems.append(f'clock throttling at idle: {", ".join(obs.throttle_flags)}')
    return Verdict(not problems, problems)


def observe(gpu_index: int) -> Observation:
    """Read load, temperature, compute processes and throttle reasons of ``gpu_index`` now."""
    sample = gt.GpuTelemetrySampler(gpu_index).sample_once()
    if sample is None:
        raise RuntimeError(f'nvidia-smi cannot be read for GPU {gpu_index}')
    return Observation(
        load1=sample.load1,
        gpu_temp_c=sample.gpu.temp_c,
        gpu_processes=len(sample.processes),
        throttle_flags=tuple(gt.throttle_flags(sample.gpu.throttle_mask)),
        gpu_index=gpu_index,
    )


def write_owner(text: str, path: Path | None = None) -> None:
    """Record who holds the exclusive lock (written after taking it; no-op without a lock dir)."""
    path = path or coord_file('heavy.lock.owner')
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + '\n', encoding='utf-8')


def clear_owner(path: Path | None = None) -> None:
    """Remove the lock-owner note when the window ends."""
    path = path or coord_file('heavy.lock.owner')
    if path is None:
        return
    path.unlink(missing_ok=True)


def overlap_line(what: str, cores: int, since: str) -> str:
    """The line a shared job posts in ``overlap.owner`` (format fixed by the host protocol)."""
    return f'{PROJECT} | {what} | cores={cores} | since {since}'


def add_overlap(line: str, path: Path | None = None, lock: Path | None = None) -> None:
    """Append a shared-job line under the file's lock, as the host protocol requires."""
    path = path or coord_file('overlap.owner')
    lock = lock or coord_file('overlap.owner.lock')
    if path is None or lock is None:
        return
    lock.parent.mkdir(parents=True, exist_ok=True)
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        with path.open('a', encoding='utf-8') as out:
            out.write(line + '\n')


def remove_overlap(line: str, path: Path | None = None, lock: Path | None = None) -> None:
    """Remove exactly our line (other projects' lines stay), under the file's lock."""
    path = path or coord_file('overlap.owner')
    lock = lock or coord_file('overlap.owner.lock')
    if path is None or lock is None or not path.exists():
        return
    with lock.open('a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        kept = [x for x in path.read_text(encoding='utf-8').splitlines() if x != line]
        path.write_text('\n'.join(kept) + ('\n' if kept else ''), encoding='utf-8')


def hold_in_effect(path: Path | None = None) -> bool:
    """``HOLD opentranscribe`` posted: no heavy start while it stands."""
    path = path or coord_file('overlap.owner')
    if path is None:
        return False
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except OSError:
        return False
    return any(x.startswith(f'HOLD {PROJECT}') for x in lines)


def compute_apps_text(gpu_index: int) -> str:
    """The card's compute processes as nvidia-smi prints them (for the leg's leftover check)."""
    return subprocess.run(
        [
            'nvidia-smi',
            f'--id={gpu_index}',
            '--query-compute-apps=pid,used_memory,process_name',
            '--format=csv,noheader',
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    ).stdout.strip()
