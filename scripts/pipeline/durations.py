"""Measured leg walls: ``.test-matrix/pipeline/durations.json``, the median of each leg's last runs.

``record`` adds the wall of every PASS leg after a run; ``apply`` gives ``plan`` the medians in place
of the ``expected_s`` guesses of ``legs.toml``. Only prep and round runs are recorded: ``check`` is
advisory and leaves no trace. Shard splits use the separate pytest-split files, written when
``prep --store-durations`` is given.
"""

from __future__ import annotations

import dataclasses
import json
import os
import statistics
from collections.abc import Iterable
from pathlib import Path

from .model import Table, Verdict
from .runner import LegResult

#: How many recent walls of a leg the median is taken over.
KEEP = 3


def default_path(repo: Path) -> Path:
    """``<repo>/.test-matrix/pipeline/durations.json``."""
    return repo / '.test-matrix' / 'pipeline' / 'durations.json'


def read(path: Path) -> dict[str, list[int]]:
    """The recorded walls per leg; a missing or unreadable file is no history."""
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(leg): [int(w) for w in walls if isinstance(w, int)]
        for leg, walls in raw.items()
        if isinstance(walls, list)
    }


def medians(history: dict[str, list[int]]) -> dict[str, int]:
    """The median of each leg's last :data:`KEEP` walls."""
    return {leg: round(statistics.median(walls[-KEEP:])) for leg, walls in history.items() if walls}


def record(path: Path, mode: str, results: Iterable[LegResult]) -> None:
    """Append each PASS leg's wall (a REUSED leg ran nothing, so it adds none); never for ``check``."""
    if mode == 'check':
        return
    history = read(path)
    changed = False
    for result in results:
        if result.verdict == Verdict.PASS:
            history[result.leg] = [*history.get(result.leg, []), result.wall_s][-KEEP:]
            changed = True
    if not changed:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(history, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    tmp.replace(path)


def apply(table: Table, path: Path) -> Table:
    """``table`` with ``expected_s`` replaced by the recorded median for each leg that has one."""
    measured = medians(read(path))
    legs = {
        leg_id: dataclasses.replace(leg, expected_s=max(1, measured[leg_id]))
        if leg_id in measured
        else leg
        for leg_id, leg in table.legs.items()
    }
    return Table(legs, table.tracks)
