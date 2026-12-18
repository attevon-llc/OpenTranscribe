"""Post-AHC eviction rules of a re-cluster, on plain groups (no database).

``evict_cannot_linked`` must evict only what a still-present conflict requires: once a speaker
is out of the group, its cannot-links no longer constrain anyone left in it. And the speakers
Phase 2.5 may match against profile clusters are those NOT in a surviving multi-member group
after BOTH eviction steps, so a speaker a gender eviction removed is still a singleton there.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.services.clustering.recluster_groups import evict_cannot_linked
from app.services.clustering.recluster_groups import grouped_speaker_ids

pytestmark = pytest.mark.unit


def _unit(v: list[float]) -> list[float]:
    a = np.array(v, dtype=np.float64)
    return list(a / np.linalg.norm(a))


def test_a_chain_of_cannot_links_evicts_only_the_shared_speaker() -> None:
    """Group [A, B, C, D], cannot-links A-B and B-C; D sits beside A.

    A-B evicts B (D pulls the centroid towards A, so B is the further of the two). B-C then
    involves a speaker who has already left, so C, who conflicts with nobody left, must stay:
    the group ends [A, C, D]. C is placed so that, against the centroid of A, C and D, it is
    further than B; a rule that still weighed the B-C pair would evict C too and leave [A, D].
    """
    a, b, c, d = 1, 2, 3, 4
    emb = {
        a: _unit([1.0, 0.0, 0.0]),
        b: _unit([0.8, 0.6, 0.0]),
        c: _unit([0.3, 0.0, 0.954]),
        d: _unit([0.99, 0.0, 0.14]),
    }
    rest = np.mean([emb[a], emb[c], emb[d]], axis=0)
    rest /= np.linalg.norm(rest)
    assert float(np.dot(emb[c], rest)) < float(np.dot(emb[b], rest))  # the trap is armed
    groups = {(0, 0): [a, b, c, d]}

    evict_cannot_linked(groups, {(a, b), (b, c)}, emb)

    assert groups[(0, 0)] == [a, c, d]


def test_control_one_cannot_link_evicts_one_speaker() -> None:
    a, b, c = 1, 2, 3
    emb = {a: _unit([1.0, 0.0, 0.0]), b: _unit([0.7, 0.7, 0.0]), c: _unit([0.9, 0.0, 0.1])}
    groups = {(0, 0): [a, b, c]}

    evict_cannot_linked(groups, {(a, b)}, emb)

    assert groups[(0, 0)] == [a, c]


def test_grouped_ids_are_read_after_the_evictions() -> None:
    """A speaker evicted from a group (and a group left with one member) is not grouped."""
    groups = {(0, 0): [1, 2, 3], (0, 1): [4], (0, 2): [5, 6]}
    groups[(0, 0)].remove(3)  # e.g. a gender eviction
    groups[(0, 2)].remove(6)  # leaves 5 alone: a singleton again

    assert grouped_speaker_ids(groups) == {1, 2}
