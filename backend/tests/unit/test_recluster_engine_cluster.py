"""Re-cluster Phase 2 asks the engine for its complete-linkage groups (``Embed.Cluster``).

``compute_similarity_groups`` keeps the tenant partition, the speaker ids and the threshold;
the engine returns one label per row. These pin the hand-off: the threshold goes out as RAW
cosine, the labels come back onto the speaker ids in row order, and a partition too small to
group never reaches the engine. Torch and scipy are no longer imported by the module at all.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any
from typing import cast

import pytest

from app.engine_client.cluster import ClusterLabels
from app.engine_client.embed import Priority
from app.services.clustering import similarity

pytestmark = pytest.mark.unit

CLUSTERING = Path(similarity.__file__).resolve().parent


@pytest.fixture
def calls(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def cluster_rows(rows, **kwargs):
        seen.append({"rows": rows, **kwargs})
        return ClusterLabels((1, 0, 1, 2), frozenset({3}))

    monkeypatch.setattr(similarity, "cluster_rows", cluster_rows)
    return seen


def _groups(rows, ids, threshold=0.75):
    return similarity.compute_similarity_groups(
        cast(Any, None), rows, ids, threshold, lambda *a, **k: None
    )


def test_labels_map_back_onto_the_speaker_ids_in_row_order(calls):
    rows = [[1.0, 0.0], [0.0, 1.0], [0.9, 0.1], [0.0, 0.0]]

    groups = _groups(rows, [11, 22, 33, 44])

    assert groups == {1: [11, 33], 0: [22], 2: [44]}
    (call,) = calls
    assert call["rows"] == rows
    assert call["min_raw_cosine"] == pytest.approx(0.75)
    assert call["priority"] is Priority.BACKFILL
    assert call["deadline_s"] == similarity.CLUSTER_DEADLINE_S


def test_a_partition_of_one_never_reaches_the_engine(calls):
    assert _groups([[1.0, 0.0]], [7]) == {}
    assert calls == []


def test_the_clustering_package_imports_neither_torch_nor_scipy():
    files = sorted(CLUSTERING.glob("*.py"))
    assert files, "scanned no files"
    heavy = {
        (path.name, name)
        for path in files
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        for name in (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
        if name.split(".")[0] in {"torch", "scipy"}
    }
    assert heavy == set()
