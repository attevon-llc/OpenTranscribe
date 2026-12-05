"""Name scheme and alias reading of the versioned chunk indices (#1232 Lane A)."""

from __future__ import annotations

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topo

R = topo.read_alias()
W = topo.write_alias()
SPEC = EmbeddingSpec(
    model="sentence-transformers/all-MiniLM-L6-v2",
    revision=None,
    dimension=384,
    window_tokens=128,
    space_type="cosinesimil",
    provider="opensearch",
)


def test_versioned_name_scheme():
    assert topo.versioned_index_name(1, 6) == f"{W}_v6_0001"
    assert topo.parse_sequence(f"{W}_v6_0012") == 12
    assert topo.parse_sequence(W) is None
    assert topo.parse_sequence(f"{W}_v6_12") is None


def test_next_name_never_reuses_a_sequence_across_versions():
    assert topo.next_index_name([], 6) == f"{W}_v6_0001"
    assert topo.next_index_name([f"{W}_v6_0003", f"{W}_v5_0007", "other"], 6) == f"{W}_v6_0008"


def test_steady_state_topology():
    t = topo.topology_from_aliases(
        {"a": {"aliases": {R: {}, W: {"is_write_index": True}}}}, legacy=False
    )
    assert (t.live_index, t.write_index, t.rewrite_indices, t.retained_indices) == (
        "a",
        "a",
        ("a",),
        (),
    )


def test_building_index_is_a_rewrite_member_but_never_read_or_written():
    t = topo.topology_from_aliases(
        {
            "a": {"aliases": {R: {}, W: {"is_write_index": True}}},
            "b": {"aliases": {W: {"is_write_index": False}}},
        },
        legacy=False,
    )
    assert t.live_index == "a"
    assert t.write_index == "a"
    assert t.rewrite_indices == ("a", "b")
    assert t.retained_indices == ("b",)


def test_legacy_concrete_index_answers_as_its_own_live_and_write_index():
    t = topo.topology_from_aliases({W: {"aliases": {R: {}}}}, legacy=True)
    assert t.legacy
    assert t.live_index == W
    assert t.write_index == W
    assert t.rewrite_indices == (W,)


def test_two_read_members_have_no_live_index():
    t = topo.topology_from_aliases(
        {"a": {"aliases": {R: {}}}, "b": {"aliases": {R: {}}}}, legacy=False
    )
    assert t.live_index is None


def test_spec_round_trips_through_meta():
    meta = {"embedding": topo.spec_to_meta(SPEC)}
    assert topo.spec_from_meta(meta) == SPEC
    assert topo.spec_from_meta({}) is None
    assert topo.spec_from_meta({"embedding": {"model": "x"}}) is None
