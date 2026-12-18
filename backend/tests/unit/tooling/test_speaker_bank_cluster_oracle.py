"""The oracle documents the Rust ``ot-cluster`` crate is checked against (plan lane RC-2)."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from speaker_bank import app_clustering
from speaker_bank import cluster_oracle

pytestmark = pytest.mark.unit


def _vectors(n: int = 40, dim: int = 16, groups: int = 5, seed: int = 3) -> np.ndarray:
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(groups, dim))
    return (centres[rng.integers(0, groups, n)] + 0.8 * rng.normal(size=(n, dim))).astype(
        np.float32
    )


def test_first_appearance_numbers_clusters_by_their_first_member() -> None:
    assert cluster_oracle.first_appearance(np.array([7, 3, 7, 9, 3])) == [0, 1, 0, 2, 1]


def test_cluster_max_distance_is_the_loosest_pair_and_zero_for_a_singleton() -> None:
    dist = np.array([[0.0, 0.1, 0.9], [0.1, 0.0, 0.4], [0.9, 0.4, 0.0]], dtype=np.float32)
    assert cluster_oracle.cluster_max_distance(dist, [0, 0, 1]) == [pytest.approx(0.1), 0.0]
    assert cluster_oracle.cluster_max_distance(dist, [0, 0, 0]) == [pytest.approx(0.9)]


def test_golden_document_carries_the_matrix_heights_and_labels_the_cut_gives() -> None:
    vectors = _vectors()
    doc = cluster_oracle.golden_document(vectors, [0.3, 0.75])

    assert doc["schema"] == cluster_oracle.GOLDEN_SCHEMA
    n = len(vectors)
    assert len(doc["condensed_f32"]) == n * (n - 1) // 2
    assert len(doc["merge_heights"]) == n - 1
    counts = [max(case["labels"]) + 1 for case in doc["cases"]]
    assert counts[0] < counts[1], "a higher threshold must split more"
    sim = app_clustering.similarity_matrix(vectors)
    expected = app_clustering.complete_linkage_groups(sim, 0.75)
    assert doc["cases"][1]["labels"] == cluster_oracle.first_appearance(expected)


def test_oracle_document_lists_only_the_merges_at_or_under_the_cut() -> None:
    vectors = _vectors()
    doc = cluster_oracle.oracle_document(vectors, 0.5, [], "key")

    assert doc["merge_heights_le_cut"] == sorted(doc["merge_heights_le_cut"])
    assert all(h <= 0.5 for h in doc["merge_heights_le_cut"])
    clusters = max(doc["labels"]) + 1
    assert len(doc["merge_heights_le_cut"]) == len(vectors) - clusters
    assert len(doc["cluster_max_distance"]) == clusters
    assert all(d <= 0.5 for d in doc["cluster_max_distance"])
