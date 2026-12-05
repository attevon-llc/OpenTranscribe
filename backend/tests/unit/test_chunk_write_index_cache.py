"""``chunk_index_topology.cached_write_index``: what its cache is keyed on.

The orphan probe (``_prune_stale_chunks``) reads by id from this index. Keyed on the space
alone, a process whose chunk plane was repointed without a generation bump got the previous
plane's index back, so the probe read an index nothing was written to and no stale chunk was
ever pruned (every ``test_chunk_pruning_opensearch`` test failed with "assert 0 == 4").
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.services.search import chunk_index_topology as topology

pytestmark = [pytest.mark.unit]


@pytest.fixture
def resolver(monkeypatch):
    """Generation fixed at 7; the topology read answers ``<write alias>_v6_0001`` and counts."""
    asked: list[str | None] = []

    def _write_index(client=None, space_key=None):
        asked.append(space_key)
        return f"{topology.write_alias(space_key)}_v6_0001"

    monkeypatch.setattr(topology, "current_generation", lambda: 7)
    monkeypatch.setattr(topology, "write_index", _write_index)
    topology.reset_live_spec_cache()
    yield asked
    topology.reset_live_spec_cache()


def test_a_repointed_plane_resolves_its_own_index_at_the_same_generation(resolver, monkeypatch):
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", "plane_a")
    assert topology.cached_write_index() == "plane_a_v6_0001"

    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", "plane_b")
    assert topology.cached_write_index() == "plane_b_v6_0001"


def test_one_plane_is_resolved_once_per_generation(resolver, monkeypatch):
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", "plane_a")

    first = topology.cached_write_index("space1")
    second = topology.cached_write_index("space1")

    assert first == second == "plane_a__space1_v6_0001"
    assert resolver == ["space1"]
