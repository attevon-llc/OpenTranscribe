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


# --- named vector spaces (#978 phase 2, SM-A) ---------------------------------------------

SPACE = "all-minilm-l6-v2-384-w128-0a1b2c3d"
OTHER = "all-mpnet-base-v2-768-w128-9f8e7d6c"


def test_the_default_family_keeps_its_names():
    assert topo.read_alias(None) == R
    assert topo.write_alias(None) == W
    assert topo.versioned_index_name(1, 6, None) == f"{W}_v6_0001"
    assert topo.all_alias() == f"{W}_all"


def test_a_space_has_its_own_aliases_and_index_names():
    assert topo.read_alias(SPACE) == f"{R}__{SPACE}"
    assert topo.write_alias(SPACE) == f"{W}__{SPACE}"
    assert topo.versioned_index_name(1, 6, SPACE) == f"{W}__{SPACE}_0001"


def test_family_names_never_collide_across_spaces_or_with_the_default():
    names = {
        topo.versioned_index_name(1, 6, None),
        topo.versioned_index_name(1, 6, SPACE),
        topo.versioned_index_name(1, 6, OTHER),
        topo.all_alias(),
        topo.read_alias(SPACE),
    }
    assert len(names) == 5
    # A space's index is not in the default family's pattern, nor the default's in a space's.
    default_prefix = topo.versioned_pattern(None).removesuffix("*")
    assert not topo.versioned_index_name(1, 6, SPACE).startswith(default_prefix)
    assert topo.parse_sequence(topo.versioned_index_name(3, 6, SPACE)) is None
    assert topo.parse_sequence(topo.versioned_index_name(3, 6, None), SPACE) is None


def test_sequence_parsing_and_next_name_per_space():
    first = topo.versioned_index_name(1, 6, SPACE)
    assert topo.parse_sequence(first, SPACE) == 1
    assert topo.parse_sequence(topo.versioned_index_name(1, 6, OTHER), SPACE) is None
    assert topo.next_index_name([first], 6, SPACE) == topo.versioned_index_name(2, 6, SPACE)
    assert topo.next_index_name([], 6, SPACE) == topo.versioned_index_name(1, 6, SPACE)
    # The default family's sequences do not advance a space's.
    assert topo.next_index_name([topo.versioned_index_name(9, 6, None)], 6, SPACE) == first


def test_every_new_index_joins_the_all_alias_and_a_space_uses_its_own_aliases():
    index = topo.versioned_index_name(1, 6, SPACE)
    actions = {
        (a.kind, a.index, a.alias, a.is_write_index) for a in topo.create_actions(index, SPACE)
    }
    assert actions == {
        ("add", index, topo.write_alias(SPACE), True),
        ("add", index, topo.read_alias(SPACE), None),
        ("add", index, topo.all_alias(), None),
    }
    # The all alias never carries a write flag: a bulk index action to it must fail loudly.
    assert all(
        a.is_write_index is None
        for a in topo.create_actions(index, SPACE)
        if a.alias == topo.all_alias()
    )


def test_space_topology_reads_only_that_spaces_aliases():
    index = topo.versioned_index_name(1, 6, SPACE)
    response = {
        index: {
            "aliases": {
                topo.read_alias(SPACE): {},
                topo.write_alias(SPACE): {"is_write_index": True},
                topo.all_alias(): {},
            }
        },
        "transcript_chunks_v6_0001": {
            "aliases": {R: {}, W: {"is_write_index": True}, topo.all_alias(): {}}
        },
    }
    t = topo.topology_from_aliases(response, legacy=False, space_key=SPACE)
    assert (t.live_index, t.write_index, t.rewrite_indices) == (index, index, (index,))
    default = topo.topology_from_aliases(response, legacy=False)
    assert default.live_index == "transcript_chunks_v6_0001"


def test_all_alias_backfill_adds_every_existing_index_without_a_write_flag():
    actions = topo.all_alias_actions(["a", "b"])
    assert [(a.kind, a.index, a.alias, a.is_write_index) for a in actions] == [
        ("add", "a", topo.all_alias(), None),
        ("add", "b", topo.all_alias(), None),
    ]


def test_spec_from_meta_ignores_the_identity_keys():
    from app.services.embeddings.space import identity_for

    meta = {"embedding": {**topo.spec_to_meta(SPEC), **identity_for(SPEC).meta_keys()}}
    assert topo.spec_from_meta(meta) == SPEC


class _Cluster:
    """An alias view of one original family and one named space."""

    def __init__(self) -> None:
        original = f"{W}_v6_0001"
        named = topo.versioned_index_name(1, space_key="mpnet-768-w128-bbbbbbbb")
        self.aliases = {
            original: {R: {}, W: {"is_write_index": True}},
            named: {
                topo.read_alias("mpnet-768-w128-bbbbbbbb"): {},
                topo.write_alias("mpnet-768-w128-bbbbbbbb"): {"is_write_index": True},
            },
        }
        self.indices = self

    def exists(self, index: str) -> bool:
        return index in self.aliases

    def exists_alias(self, name: str) -> bool:
        return any(name in aliases for aliases in self.aliases.values())

    def get_alias(self, name: str | None = None, index: str | None = None, **_: object):
        wanted = (name or "").split(",")
        return {
            idx: {"aliases": {a: v for a, v in aliases.items() if _matches(a, wanted)}}
            for idx, aliases in self.aliases.items()
            if any(_matches(a, wanted) for a in aliases)
        }


def _matches(alias: str, patterns: list[str]) -> bool:
    return any(alias == p or (p.endswith("*") and alias.startswith(p[:-1])) for p in patterns)


def test_live_indices_names_every_familys_live_index():
    cluster = _Cluster()

    assert topo.live_indices(cluster) == tuple(sorted(cluster.aliases))
