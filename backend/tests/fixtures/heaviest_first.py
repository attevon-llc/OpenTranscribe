"""Collection plugin: run the heaviest test files first, so the long pole starts at t=0.

``--dist loadgroup`` (pytest-xdist 3.8.0, ``LoadScopeScheduling.schedule``) builds its work queue by
walking the collection in order (``unsorted_workqueue.setdefault(scope, {})``) and, unless
``--loadscopereorder`` is given, keeps that insertion order; ``_assign_work_unit`` then pops from the
front. Under loadgroup the scope of a test is its own node id, or its ``xdist_group`` name, so the
units are single tests and groups. The collection order is therefore the order work is handed out:
ordering the collection by file weight puts the slowest files at the front of the queue and the
cheap ones last, which fills the tail of the run instead of leaving one worker alone on a 120 s file.

Weights come from ``backend/tests/.test_durations`` (the pytest-split JSON the CI shards already use).
Per-file sums; a file with no timing gets the median of the known sums. Order inside a file is kept
(stable sort), so an ``xdist_group`` stays contiguous, and every xdist worker computes the same
permutation from the same file, which xdist requires (it aborts on differing collections). With no
durations file the hook does nothing.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Mapping
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

DURATIONS_FILE = Path(__file__).resolve().parents[1] / ".test_durations"


def file_weights(durations: Mapping[str, float]) -> dict[str, float]:
    """Sum a pytest-split ``{nodeid: seconds}`` mapping per file."""
    weights: dict[str, float] = {}
    for nodeid, seconds in durations.items():
        path = nodeid.split("::", 1)[0]
        weights[path] = weights.get(path, 0.0) + float(seconds)
    return weights


def heaviest_first(nodeids: Sequence[str], durations: Mapping[str, float]) -> list[int]:
    """Return the permutation of ``nodeids`` indexes: files by descending weight, in-file order kept."""
    weights = file_weights(durations)
    if not weights:
        return list(range(len(nodeids)))
    median = statistics.median(weights.values())
    files = [nid.split("::", 1)[0] for nid in nodeids]
    # Python's sort is stable, so equal-weight files and the tests inside a file keep collection order.
    return sorted(range(len(nodeids)), key=lambda i: -weights.get(files[i], median))


def _load(path: Path) -> dict[str, float]:
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return (
        {k: v for k, v in raw.items() if isinstance(v, (int, float))}
        if isinstance(raw, dict)
        else {}
    )


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: Any, items: list[Any]) -> None:
    order = heaviest_first([item.nodeid for item in items], _load(DURATIONS_FILE))
    items[:] = [items[i] for i in order]
