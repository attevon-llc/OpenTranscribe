"""The swap of a chunk-index rebuild: order, verification and the failure path (#1232 Lane A).

The cluster is a recording stand-in; no index is touched. What is pinned:

- the live index is frozen before the catch-up and unfrozen after the swap, on BOTH paths;
- the dirty files are re-copied before the verify;
- the model is activated only after the verify passes, and the aliases move in ONE call;
- a verification failure never moves an alias and leaves the previous model active.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_disk as disk
from app.services.search import chunk_rebuild_run as runs
from app.services.search import chunk_rebuild_verify as verify
from app.services.search.chunk_index_topology import ChunkIndexTarget
from tests.unit.support._fake_liveness_redis import FakeRedis
from tests.unit.support._rebuild_run_store import MemoryRunStore

LIVE = "transcript_chunks_v6_0001"
NEW = "transcript_chunks_v6_0002"
SPEC = EmbeddingSpec(
    model="sentence-transformers/all-mpnet-base-v2",
    revision=None,
    dimension=768,
    window_tokens=128,
    space_type="cosinesimil",
    provider="remote",
)


def _bucket(uuid: str, count: int, users: list[int]) -> dict[str, Any]:
    source = {"accessible_user_ids": users, "availability": "available"}
    return {
        "key": {"file": uuid},
        "doc_count": count,
        "sample": {"hits": {"hits": [{"_source": source}]}},
    }


class _Cluster:
    """Answers the composite verify per index and records every structural call."""

    def __init__(self, files: dict[str, list[dict[str, Any]]]) -> None:
        self.files = files
        #: Files the live index shows as indexed since the run started (the catch-up belt).
        self.recent: dict[str, list[str]] = {}
        self.calls: list[tuple[str, Any]] = []
        self.client = MagicMock()
        self.client.search.side_effect = self._search
        self.client.indices.put_settings.side_effect = lambda index, body: self.calls.append(
            ("settings", (index, body))
        )
        self.client.indices.update_aliases.side_effect = lambda body: self.calls.append(
            ("aliases", body)
        )

    def _search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        composite = body["aggs"]["files"]["composite"]
        if "after" in composite:
            buckets: list[dict[str, Any]] = []
        elif "range" in body.get("query", {}):
            buckets = [{"key": {"file": uuid_}} for uuid_ in self.recent.get(index, [])]
        else:
            buckets = self.files.get(index, [])
        return {"aggregations": {"files": {"buckets": buckets, "after_key": None}}}

    def frozen_states(self, index: str) -> list[bool]:
        return [
            b["index"]["blocks"]["write"]
            for kind, (name, b) in ((k, v) for k, v in self.calls if k == "settings")
            if name == index and "blocks" in b.get("index", {})
        ]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch):
    redis = FakeRedis()
    monkeypatch.setattr(runs, "get_request_redis", lambda: redis)
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: redis)
    monkeypatch.setattr("app.services.chat.retrieval_cache.bump_corpus_version", lambda: None)
    activated: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "_activate", lambda name, _ml: activated.append(name))
    run = runs.RebuildRun(
        run_id="run-1",
        state=runs.RebuildState.BUILDING.value,
        source_index=LIVE,
        target_index=NEW,
        model_name="huggingface/sentence-transformers/all-mpnet-base-v2",
        previous_model_name="huggingface/sentence-transformers/all-MiniLM-L6-v2",
        spec=SPEC,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=1,
    )
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    assert runs.create_run(run)
    return run, activated, monkeypatch


def _state() -> str:
    run = runs.load_run("run-1")
    assert run is not None
    return run.state


def _install(monkeypatch: pytest.MonkeyPatch, cluster: _Cluster) -> None:
    from app.services.opensearch_service import client as os_client

    monkeypatch.setattr(os_client, "opensearch_client", cluster.client)


def test_a_verified_rebuild_swaps_in_one_call_after_the_catch_up(world):
    run, activated, monkeypatch = world
    same = [_bucket("a", 3, [1]), _bucket("b", 2, [1, 2])]
    cluster = _Cluster({LIVE: same, NEW: same})
    _install(monkeypatch, cluster)
    runs.mark_dirty({"b"})
    copied: list[list[str]] = []

    def recopy(target: ChunkIndexTarget, uuids: list[str]) -> set[str]:
        assert cluster.frozen_states(LIVE) == [True], "catch-up ran before the freeze"
        assert target.index == NEW
        copied.append(uuids)
        return set()

    chunk_rebuild.swap(run, recopy)

    assert copied == [["b"]]
    assert activated == [run.model_name]
    alias_calls = [body for kind, body in cluster.calls if kind == "aliases"]
    assert len(alias_calls) == 1
    assert {"add": {"index": NEW, "alias": "transcript_search"}} in alias_calls[0]["actions"]
    assert cluster.frozen_states(LIVE) == [True, False]
    assert _state() == runs.RebuildState.SWAPPED.value


def test_a_write_whose_dirty_mark_was_lost_is_still_recopied(world):
    """A Redis blip loses a dirty mark; the live index's own ``indexed_at`` still names it."""
    run, _activated, monkeypatch = world
    same = [_bucket("a", 3, [1])]
    cluster = _Cluster({LIVE: same, NEW: same})
    cluster.recent[LIVE] = ["a"]
    _install(monkeypatch, cluster)
    copied: list[list[str]] = []

    def recopy(target: ChunkIndexTarget, uuids: list[str]) -> set[str]:
        copied.append(uuids)
        return set()

    chunk_rebuild.swap(run, recopy)

    assert copied == [["a"]]


def test_a_rebuild_that_still_differs_after_a_recopy_never_moves_an_alias(world):
    run, activated, monkeypatch = world
    cluster = _Cluster({LIVE: [_bucket("a", 3, [1])], NEW: [_bucket("a", 3, [1, 9])]})
    _install(monkeypatch, cluster)

    with pytest.raises(chunk_rebuild.RebuildVerificationError):
        chunk_rebuild.swap(run, lambda target, uuids: set())

    assert [kind for kind, _ in cluster.calls if kind == "aliases"] == []
    assert activated == []
    assert cluster.frozen_states(LIVE) == [True, False]
    assert _state() == runs.RebuildState.FAILED.value


def test_a_file_postgres_no_longer_has_does_not_block_the_swap(world):
    run, _activated, monkeypatch = world
    cluster = _Cluster(
        {LIVE: [_bucket("a", 3, [1]), _bucket("gone", 1, [1])], NEW: [_bucket("a", 3, [1])]}
    )
    _install(monkeypatch, cluster)

    chunk_rebuild.swap(run, lambda target, uuids: {"gone"} & set(uuids))

    assert _state() == runs.RebuildState.SWAPPED.value


def test_mismatch_covers_counts_access_and_one_sided_files():
    live: dict[str, verify.Fingerprint] = {
        "a": (3, (1,), None, "available"),
        "b": (1, (1,), None, "available"),
    }
    built: dict[str, verify.Fingerprint] = {
        "a": (3, (1, 2), None, "available"),
        "c": (1, (1,), None, "available"),
    }
    assert verify.mismatched_files(live, built) == {"a", "b", "c"}
    assert verify.mismatched_files(live, dict(live)) == set()


@pytest.mark.parametrize(
    ("watermark", "used", "crosses"),
    [
        ("90%", 50, False),
        ("90%", 85, True),
        ("0.5", 45, True),
        ("20b", 75, True),
        ("5b", 70, False),
    ],
)
def test_the_disk_guard_reads_both_watermark_forms(watermark: str, used: int, crosses: bool):
    assert (
        disk.would_cross_high_watermark(
            total_bytes=100, used_bytes=used, needed_bytes=10, watermark=watermark
        )
        is crosses
    )
