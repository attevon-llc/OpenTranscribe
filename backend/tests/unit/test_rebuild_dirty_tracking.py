"""Ordinary bulk writes mark their files dirty only while a chunk rebuild is active (#1232 A).

A rebuild copies the corpus into a new index while the live one keeps taking writes; those
writes land only in the live write index, so the swap must re-copy exactly the files they
touched. Marking nothing outside a run keeps the steady state at one Redis ``GET`` per write.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_rebuild_run as runs
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.indexing.bulk import BulkIndexMixin
from tests.unit._fake_liveness_redis import FakeRedis

SPEC = EmbeddingSpec(
    model="sentence-transformers/all-MiniLM-L6-v2",
    revision=None,
    dimension=384,
    window_tokens=128,
    space_type="cosinesimil",
    provider="opensearch",
)


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    fake = FakeRedis()
    monkeypatch.setattr(runs, "get_redis", lambda: fake)
    return fake


def _docs(*uuids: str) -> list[dict[str, Any]]:
    return [{"file_uuid": u, "chunk_index": 0} for u in uuids]


def test_a_write_during_an_active_run_marks_its_files_dirty(redis: FakeRedis):
    assert runs.claim_active("run-1")
    BulkIndexMixin()._before_bulk_write(_docs("a", "b", "a"))
    assert runs.dirty_count("run-1") == 2
    assert runs.pop_dirty("run-1") == ["a", "b"]
    assert runs.dirty_count("run-1") == 0


def test_a_write_with_no_active_run_marks_nothing(redis: FakeRedis):
    BulkIndexMixin()._before_bulk_write(_docs("a"))
    assert redis.sets == {}


def test_the_rebuilds_own_writes_mark_nothing(redis: FakeRedis):
    assert runs.claim_active("run-1")
    writer = BulkIndexMixin()
    writer.target_index = ChunkIndexTarget("transcript_chunks_v6_0002", SPEC, None, "m")
    writer._before_bulk_write(_docs("a"))
    assert runs.dirty_count("run-1") == 0


def test_failed_copies_return_to_the_dirty_set_for_the_catch_up(redis: FakeRedis):
    runs.record_failed("run-1", ["x"])
    assert runs.requeue_failed("run-1") == 1
    assert runs.pop_dirty("run-1") == ["x"]


def test_only_one_run_holds_the_slot(redis: FakeRedis):
    assert runs.claim_active("run-1")
    assert not runs.claim_active("run-2")
    runs.release_active("run-2")
    assert runs.active_run_id() == "run-1"
    runs.release_active("run-1")
    assert runs.active_run_id() is None
