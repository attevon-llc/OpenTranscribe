"""Read one benchmark run directory: ``run.json``, ``hyp/<id>.json`` and ``vram.tsv``.

The directory is what ``scripts/bench/stack-app-runs.py upload`` writes. Every file is optional here:
a missing one is reported as "not measured" by the report, never replaced by a default.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from parity.schema import Hypothesis, SchemaError, load_hypotheses


@dataclass(slots=True)
class VramTrace:
    r"""Card memory samples of one run (``vram.tsv``: ``<unix time>\t<MiB>`` per line)."""

    peak_mib: int
    first_mib: int
    samples: int


@dataclass(slots=True)
class RunInput:
    """One run directory as read: its ``run.json`` jobs, hypotheses, VRAM trace and problems found."""

    label: str
    path: Path
    summary: dict[str, Any] | None
    jobs: dict[str, dict[str, Any]]
    hyps: dict[str, Hypothesis]
    vram: VramTrace | None
    problems: list[str] = field(default_factory=list)


def read_vram(path: Path) -> VramTrace | None:
    """Peak and first sample of ``vram.tsv``; ``None`` when the file is missing or holds no sample."""
    if not path.is_file():
        return None
    values: list[int] = []
    for line in path.read_text(encoding='utf-8').splitlines():
        parts = line.split('\t')
        if len(parts) == 2 and parts[1].strip().isdigit():
            values.append(int(parts[1]))
    if not values:
        return None
    return VramTrace(peak_mib=max(values), first_mib=values[0], samples=len(values))


def load_run(label: str, path: Path) -> RunInput:
    """Load ``path``; a malformed ``run.json`` or hypothesis raises ``SchemaError``."""
    if not path.is_dir():
        raise SchemaError(f'{path}: not a run directory')
    problems: list[str] = []
    summary: dict[str, Any] | None = None
    run_json = path / 'run.json'
    if run_json.is_file():
        try:
            summary = json.loads(run_json.read_text(encoding='utf-8'))
        except json.JSONDecodeError as exc:
            raise SchemaError(f'{run_json}: {exc}') from exc
        if not isinstance(summary, dict) or not isinstance(summary.get('jobs'), dict):
            raise SchemaError(f'{run_json}: expected an object with a "jobs" object')
    else:
        problems.append('run.json is missing: speed, stage times and failures are not measured')
    hyp_dir = path / 'hyp'
    hyps = load_hypotheses(hyp_dir) if hyp_dir.is_dir() else {}
    if not hyps:
        problems.append('no hypotheses under hyp/: no accuracy can be scored')
    return RunInput(
        label=label,
        path=path,
        summary=summary,
        jobs=dict(summary['jobs']) if summary else {},
        hyps=hyps,
        vram=read_vram(path / 'vram.tsv'),
        problems=problems,
    )
