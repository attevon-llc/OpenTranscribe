"""Names and stamps a tenant move relies on (#978 SM-C)."""

from __future__ import annotations

import pytest

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild_run as runs
from app.services.search.chunk_rebuild_run import RebuildState
from tests.unit.support._rebuild_run_store import holds_slot

pytestmark = pytest.mark.unit

SPEC = EmbeddingSpec("m/x", None, 384, 128, "cosinesimil", "remote")


@pytest.mark.parametrize(
    ("index", "expected"),
    [
        (
            "transcript_chunks__all-minilm-l6-v2-384-w128-ab12cd34_0001",
            "all-minilm-l6-v2-384-w128-ab12cd34",
        ),
        ("transcript_chunks__a_b-9-w1-ff_0123", "a_b-9-w1-ff"),
        ("transcript_chunks_v6_0001", None),
        ("transcript_chunks__no-sequence", None),
        ("other__key_0001", None),
    ],
)
def test_the_space_key_is_read_from_a_named_familys_index_name(index, expected):
    assert topology.space_key_of_index(index) == expected


def test_a_name_built_for_a_space_reads_back_to_the_same_key():
    name = topology.versioned_index_name(3, space_key="my-space-384-w128-aabbccdd")

    assert topology.space_key_of_index(name) == "my-space-384-w128-aabbccdd"


def test_a_run_targets_the_family_it_writes_into_with_that_familys_stamp():
    key = "my-space-384-w128-aabbccdd"
    moved = _run(topology.versioned_index_name(1, space_key=key))
    original = _run(topology.versioned_index_name(2))

    assert moved.target().space_stamp == key
    assert original.target().space_stamp == "default"


@pytest.mark.parametrize(
    ("state", "kind", "holds"),
    [
        ("building", "rebuild", True),
        ("building", "tenant_move", True),
        ("swapping", "tenant_move", True),
        ("rolling_back", "tenant_move", True),
        ("swapped", "rebuild", True),
        ("swapped", "copy", True),
        ("swapped", "tenant_move", False),
        ("retired", "rebuild", False),
        ("failed", "tenant_move", False),
        ("cancelled", "tenant_move", False),
        ("rolled_back", "tenant_move", False),
    ],
)
def test_which_states_hold_the_one_run_slot(state, kind, holds):
    assert holds_slot(state, kind) is holds


def test_a_swapped_stamp_is_kept_when_the_run_settles(monkeypatch):
    run = _run("transcript_chunks_v6_0001")
    run.swapped_at = 123.0
    monkeypatch.setattr(runs, "store", _Noop())  # set_state saves; the stand-in just accepts

    runs.set_state(run, RebuildState.SWAPPED)

    assert run.swapped_at == 123.0, "a tenant move stamps its flip time before it settles"


class _Noop:
    def update(self, run):
        return None


def _run(target_index: str) -> runs.RebuildRun:
    return runs.RebuildRun(
        run_id="r",
        state="building",
        source_index="s",
        target_index=target_index,
        model_name="m",
        previous_model_name="p",
        spec=SPEC,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=None,
    )
