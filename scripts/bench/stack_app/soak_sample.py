"""What a soak records every few seconds: card memory, the target project's containers, health.

Only containers carrying the target's compose project label are ever named to Docker
(`docker ps --filter label=...`, then `docker stats --no-stream` and `docker inspect` on those
names), so another project's containers on the shared daemon are never read.
"""

from __future__ import annotations

import json
import subprocess
import time
from typing import Any

from . import metrics
from .target import AppTarget

PROJECT_LABEL = 'com.docker.compose.project'
_UNITS = {
    'b': 1 / 1048576,
    'kib': 1 / 1024,
    'kb': 1000 / 1048576,
    'mib': 1.0,
    'mb': 1e6 / 1048576,
    'gib': 1024.0,
    'gb': 1e9 / 1048576,
}


def _docker(*argv: str) -> str:
    """Stdout of one docker call; raises ``subprocess.SubprocessError`` or ``OSError``."""
    return subprocess.run(
        ['docker', *argv], check=True, capture_output=True, text=True, timeout=60
    ).stdout


def parse_mem_mib(text: str) -> float:
    """The used part of a ``docker stats`` MemUsage (``123.4MiB / 62GiB``) in MiB."""
    used = text.split('/')[0].strip()
    digits = used.rstrip('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ')
    return round(float(digits) * _UNITS[used[len(digits) :].lower()], 1)


def project_containers(project: str) -> list[str]:
    """Names of every container (running or not) of the compose ``project``."""
    out = _docker(
        'ps', '-a', '--filter', f'label={PROJECT_LABEL}={project}', '--format', '{{.Names}}'
    )
    return sorted(line for line in out.splitlines() if line)


def container_memory(names: list[str]) -> dict[str, float]:
    """Memory in MiB of each named container, from one ``docker stats --no-stream``."""
    if not names:
        return {}
    out = _docker('stats', '--no-stream', '--format', '{{json .}}', *names)
    docs = [json.loads(line) for line in out.splitlines() if line.strip()]
    return {d['Name']: parse_mem_mib(d['MemUsage']) for d in docs}


def restart_counts(names: list[str]) -> dict[str, int]:
    """``RestartCount`` of each named container, from one ``docker inspect``."""
    if not names:
        return {}
    out = _docker('inspect', '-f', '{{.Name}} {{.RestartCount}}', *names)
    pairs = (line.rsplit(' ', 1) for line in out.splitlines() if line.strip())
    return {name.lstrip('/'): int(count) for name, count in pairs}


def health_ok(doc: dict[str, Any]) -> bool:
    """True when the engine's ``/healthz`` says it is serving and ready."""
    return 'error' not in doc and doc.get('status') == 'ok' and doc.get('state') == 'ready'


def take_sample(
    target: AppTarget, gpu: int, elapsed_s: float, progress: dict[str, Any]
) -> dict[str, Any]:
    """One row of ``samples.jsonl``. A failed probe leaves its field empty and says why."""
    row: dict[str, Any] = {
        't': round(time.time(), 3),
        'elapsed_s': round(elapsed_s, 1),
        'progress': progress,
        'in_flight': progress.get('in_flight', 0),
        'errors': progress.get('errors', 0),
        'probe_errors': [],
    }
    card = metrics.smi(gpu, '--query-gpu=memory.used')
    row['vram_mib'] = int(card) if card.isdigit() else None
    doc = metrics.healthz(target.engine_container)
    row['health_ok'] = health_ok(doc)
    row['health'] = {k: doc.get(k) for k in ('status', 'state', 'error')}
    try:
        names = project_containers(target.project)
        row['containers'] = container_memory(names)
        row['restarts'] = restart_counts(names)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as exc:
        row['containers'], row['restarts'] = {}, {}
        row['probe_errors'].append(repr(exc))
    return row
