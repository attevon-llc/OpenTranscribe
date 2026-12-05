"""Copy-mode rebuild (#1076 SQ-M): ``_reindex`` keeps the vectors, Lane A swaps unchanged.

The cluster is a recording stand-in. Pinned: the reindex request shape (no ``dest.pipeline``, so
the final pipeline fills the new fields), how a tasks-API answer is read, that a copy run takes
the live index's own vector space, never activates a model, aborts the swap when a sampled
vector did not arrive, and the poll task's re-queue / finalize / deadline behaviour.
"""

from __future__ import annotations

import time
from typing import Any
from unittest.mock import MagicMock

import pytest

from app.services.embeddings.types import EmbeddingSpec
from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import chunk_rebuild_verify as verify
from app.services.search import copy_rebuild
from app.services.search.copy_rebuild import CopyState
from app.tasks import chunk_copy_task
from tests.unit._fake_liveness_redis import FakeRedis
from tests.unit._rebuild_run_store import MemoryRunStore

LIVE = "transcript_chunks_v6_0001"
NEW = "transcript_chunks_v6_0002"
RUN_ID = "5b0c1f7e-3a52-4c1d-9a55-0f2d4f1f6a10"
SPEC = EmbeddingSpec(
    "sentence-transformers/all-MiniLM-L6-v2", None, 384, 128, "cosinesimil", "remote"
)


def test_the_reindex_body_leaves_the_destination_pipeline_unset():
    body = copy_rebuild.reindex_body(LIVE, NEW)
    assert body["source"]["index"] == LIVE
    assert body["dest"]["index"] == NEW
    assert "pipeline" not in body["dest"], "the target's final_pipeline must be the only one"
    assert body["dest"]["op_type"] == "create"


def test_start_reindex_runs_in_the_background_and_returns_the_task_id():
    client = MagicMock()
    client.reindex.return_value = {"task": "node:42"}
    run = _run(kind=runs.RUN_KIND_COPY)
    copy_rebuild._client.opensearch_client = client
    try:
        assert copy_rebuild.start_reindex(run) == "node:42"
    finally:
        copy_rebuild._client.opensearch_client = None
    assert client.reindex.call_args.kwargs["wait_for_completion"] is False


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({"completed": False, "task": {"status": {"created": 5, "total": 10}}}, CopyState.RUNNING),
        ({"completed": True, "response": {"total": 10, "created": 10}}, CopyState.DONE),
        ({"completed": True, "response": {"total": 10, "created": 9}}, CopyState.FAILED),
        (
            {"completed": True, "response": {"total": 1, "created": 1, "failures": [{"x": 1}]}},
            CopyState.FAILED,
        ),
        (
            {"completed": True, "response": {"total": 1, "created": 1, "timed_out": True}},
            CopyState.FAILED,
        ),
        ({"completed": True, "error": {"type": "boom"}}, CopyState.FAILED),
    ],
)
def test_a_tasks_answer_is_read_into_a_state(answer: dict[str, Any], state: CopyState):
    assert copy_rebuild.interpret_task(answer).state == state


def test_the_running_answer_reports_progress():
    progress = copy_rebuild.interpret_task(
        {"completed": False, "task": {"status": {"created": 5, "total": 10}}}
    )
    assert (progress.created, progress.total) == (5, 10)


# --- run kind and the vector space ------------------------------------------------------


def _run(kind: str = runs.RUN_KIND_COPY) -> runs.RebuildRun:
    return runs.RebuildRun(
        run_id=RUN_ID,
        state=runs.RebuildState.BUILDING.value,
        source_index=LIVE,
        target_index=NEW,
        model_name="m",
        previous_model_name="m",
        spec=SPEC,
        ml_model_id=None,
        previous_ml_model_id=None,
        build_pipeline=None,
        triggered_by=1,
        kind=kind,
    )


def test_the_kind_is_written_to_the_run_row_and_read_back():
    values = runs._row_values(_run(kind=runs.RUN_KIND_COPY))
    assert values["kind"] == "copy"
    assert runs._row_values(_run(kind=runs.RUN_KIND_REBUILD))["kind"] == "rebuild"


@pytest.fixture
def copy_begin_world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    created: dict[str, Any] = {}
    monkeypatch.setattr(chunk_rebuild._client, "opensearch_client", MagicMock())
    monkeypatch.setattr(
        topology,
        "describe",
        lambda c=None: topology.ChunkTopology(
            legacy=False, read_indices=(LIVE,), write_index=LIVE, rewrite_indices=(LIVE,)
        ),
    )
    monkeypatch.setattr(
        topology,
        "index_meta",
        lambda index, client=None: {"embedding": topology.spec_to_meta(SPEC)},
    )
    monkeypatch.setattr(topology, "list_versioned_indices", lambda c=None: [LIVE])
    monkeypatch.setattr(chunk_rebuild, "disk_refusal", lambda c, i: None)
    monkeypatch.setattr(chunk_rebuild, "apply_alias_actions", lambda c, a: None)
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    monkeypatch.setattr(runs, "get_request_redis", lambda: FakeRedis())
    import app.services.search.index_admin as admin

    monkeypatch.setattr(
        admin, "create_versioned_index", lambda index, spec, **kw: created.update(spec=spec)
    )
    return created


def test_a_copy_run_takes_the_live_indexs_vector_space(copy_begin_world: dict[str, Any]):
    run = chunk_rebuild.begin_rebuild(
        model_name="some-other-model",
        ml_model_id=None,
        previous_model_name="m",
        previous_ml_model_id=None,
        triggered_by=1,
        kind=runs.RUN_KIND_COPY,
    )

    assert run.kind == "copy"
    assert copy_begin_world["spec"] == SPEC
    assert run.spec == SPEC


# --- the vector sample ------------------------------------------------------------------


def test_cosine_of_identical_vectors_is_one_and_a_length_mismatch_is_not_kept():
    assert verify.vector_cosine([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]) == pytest.approx(1.0)
    assert verify.vector_cosine([1.0, 0.0], [0.0, 1.0]) == pytest.approx(0.0)
    assert verify.vector_cosine([1.0, 0.0], [1.0]) == 0.0
    assert verify.vector_cosine([0.0, 0.0], [1.0, 1.0]) == 0.0


class _VectorCluster:
    """``search`` returns the live sample (the same hits for each plane's query)."""

    def __init__(self, live: dict[str, list[float]], target: dict[str, list[float] | None]) -> None:
        self.client = MagicMock()
        self.searches: list[dict[str, Any]] = []
        self.client.search.side_effect = self._search
        self.client.mget.side_effect = lambda index, body: {
            "docs": [
                {
                    "_id": d["_id"],
                    "found": d["_id"] in target,
                    "_source": {"embedding": target.get(d["_id"])},
                }
                for d in body["docs"]
            ]
        }
        self._live = live

    def _search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.searches.append(body)
        first = len(self.searches) == 1
        hits = (
            [{"_id": k, "_source": {"embedding": v}} for k, v in self._live.items()]
            if first
            else []
        )
        return {"hits": {"hits": hits}}


def test_a_vector_that_arrived_intact_is_not_reported():
    vec = {"a": [0.1, 0.2, 0.3], "b": [0.3, 0.2, 0.1]}
    cluster = _VectorCluster(vec, dict(vec))
    assert verify.vector_mismatches(cluster.client, LIVE, NEW, before_epoch=time.time()) == []


def test_missing_changed_and_absent_vectors_are_reported():
    live = {"a": [1.0, 0.0], "b": [1.0, 0.0], "c": [1.0, 0.0], "ok": [1.0, 0.0]}
    target = {"a": [0.0, 1.0], "c": None, "ok": [1.0, 0.0]}  # b missing entirely
    cluster = _VectorCluster(live, target)
    bad = verify.vector_mismatches(cluster.client, LIVE, NEW, before_epoch=time.time())
    assert bad == ["a", "b", "c"]


def test_the_sample_is_stratified_over_the_doc_types_and_skips_rewritten_documents():
    cluster = _VectorCluster({"a": [1.0]}, {"a": [1.0]})
    verify.vector_mismatches(cluster.client, LIVE, NEW, before_epoch=1_700_000_000.0)
    assert len(cluster.searches) == 3, "one query per doc type"
    for body in cluster.searches:
        filters = body["query"]["function_score"]["query"]["bool"]["filter"]
        assert {"exists": {"field": "embedding"}} in filters
        assert any("range" in f and "indexed_at" in f["range"] for f in filters)
        assert body["size"] <= 67


# --- the swap of a copy run --------------------------------------------------------------


@pytest.fixture
def swap_world(monkeypatch: pytest.MonkeyPatch):
    redis = FakeRedis()
    monkeypatch.setattr(runs, "get_request_redis", lambda: redis)
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: redis)
    monkeypatch.setattr("app.services.chat.retrieval_cache.bump_corpus_version", lambda: None)
    activated: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "_activate", lambda name, _ml: activated.append(name))
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    assert runs.create_run(_run())
    client = MagicMock()
    client.search.return_value = {"aggregations": {"files": {"buckets": [], "after_key": None}}}
    monkeypatch.setattr(chunk_rebuild._client, "opensearch_client", client)
    return client, activated, monkeypatch


def test_a_copy_swap_activates_no_model_and_checks_the_vectors(swap_world):
    client, activated, monkeypatch = swap_world
    seen: list[tuple[str, str]] = []

    def record(client: Any, live: str, target: str, *, before_epoch: float) -> list[str]:
        seen.append((live, target))
        return []

    monkeypatch.setattr(verify, "vector_mismatches", record)
    run = runs.load_run(RUN_ID)
    assert run is not None
    chunk_rebuild.swap(run, lambda target, uuids: set())
    assert activated == []
    assert seen == [(LIVE, NEW)]
    loaded = runs.load_run(RUN_ID)
    assert loaded is not None and loaded.state == runs.RebuildState.SWAPPED.value


def test_a_copy_swap_aborts_when_a_sampled_vector_did_not_arrive(swap_world):
    client, activated, monkeypatch = swap_world
    monkeypatch.setattr(verify, "vector_mismatches", lambda *a, **k: ["a"])
    run = runs.load_run(RUN_ID)
    assert run is not None
    with pytest.raises(chunk_rebuild.RebuildVerificationError):
        chunk_rebuild.swap(run, lambda target, uuids: set())
    client.indices.update_aliases.assert_not_called()
    loaded = runs.load_run(RUN_ID)
    assert loaded is not None and loaded.state == runs.RebuildState.FAILED.value


def test_a_rebuild_run_does_not_run_the_vector_check(swap_world):
    client, activated, monkeypatch = swap_world
    store = MemoryRunStore()
    monkeypatch.setattr(runs, "store", store)
    monkeypatch.setattr(runs, "release_active", lambda run_id: None)
    run = _run(kind=runs.RUN_KIND_REBUILD)
    assert store.insert(run)
    monkeypatch.setattr(verify, "vector_mismatches", lambda *a, **k: pytest.fail("called"))
    chunk_rebuild.swap(run, lambda target, uuids: set())
    assert activated == ["m"]


# --- the poll task -----------------------------------------------------------------------


@pytest.fixture
def poll_world(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    redis = FakeRedis()
    monkeypatch.setattr(runs, "get_request_redis", lambda: redis)
    assert runs.create_run(_run())
    requeued: list[dict[str, Any]] = []
    finalized: list[str] = []
    failed: list[str] = []
    monkeypatch.setattr(
        chunk_copy_task.poll_chunk_copy_task,
        "apply_async",
        lambda args, countdown: requeued.append({"args": args, "countdown": countdown}),
    )
    from app.tasks import chunk_rebuild_task

    monkeypatch.setattr(
        chunk_rebuild_task.finalize_chunk_rebuild_task,
        "delay",
        lambda run_id: finalized.append(run_id),
    )
    monkeypatch.setattr(chunk_rebuild, "fail", lambda run, sentence: failed.append(sentence))
    cancelled: list[str] = []
    monkeypatch.setattr(copy_rebuild, "cancel_reindex", lambda task_id: cancelled.append(task_id))
    return requeued, finalized, failed, cancelled, monkeypatch


def _answer(monkeypatch: pytest.MonkeyPatch, progress: copy_rebuild.CopyProgress) -> None:
    monkeypatch.setattr(copy_rebuild, "poll", lambda task_id: progress)


def test_a_running_copy_requeues_itself_with_the_same_deadline(poll_world):
    requeued, finalized, failed, _c, mp = poll_world
    _answer(mp, copy_rebuild.CopyProgress(CopyState.RUNNING, 5, 10))
    deadline = time.time() + 1000
    out = chunk_copy_task.poll_chunk_copy_task(RUN_ID, "node:1", deadline)
    assert out["status"] == "running"
    assert requeued == [
        {"args": [RUN_ID, "node:1", deadline], "countdown": chunk_copy_task.POLL_SECONDS}
    ]
    assert finalized == [] and failed == []


def test_a_finished_copy_counts_its_one_batch_and_finalizes(poll_world):
    requeued, finalized, _f, _c, mp = poll_world
    _answer(mp, copy_rebuild.CopyProgress(CopyState.DONE, 10, 10))
    mp.setattr(runs, "count_batch_done", lambda run_id: 1)
    chunk_copy_task.poll_chunk_copy_task(RUN_ID, "node:1", time.time() + 1000)
    assert finalized == [RUN_ID] and requeued == []


def test_a_failed_copy_fails_the_run_without_finalizing(poll_world):
    _r, finalized, failed, _c, mp = poll_world
    _answer(mp, copy_rebuild.CopyProgress(CopyState.FAILED, detail="boom"))
    chunk_copy_task.poll_chunk_copy_task(RUN_ID, "node:1", time.time() + 1000)
    assert finalized == [] and len(failed) == 1


def test_a_copy_past_its_deadline_is_cancelled_and_fails_the_run(poll_world):
    requeued, finalized, failed, cancelled, mp = poll_world
    _answer(mp, copy_rebuild.CopyProgress(CopyState.RUNNING))
    chunk_copy_task.poll_chunk_copy_task(RUN_ID, "node:1", time.time() - 1)
    assert cancelled == ["node:1"] and len(failed) == 1 and requeued == []


def test_an_unreadable_cluster_is_not_a_verdict_on_the_copy(poll_world):
    from opensearchpy.exceptions import ConnectionError as OsConnectionError

    requeued, finalized, failed, _c, mp = poll_world

    def down(task_id: str) -> copy_rebuild.CopyProgress:
        raise OsConnectionError("N/A", "down", Exception("down"))

    mp.setattr(copy_rebuild, "poll", down)
    chunk_copy_task.poll_chunk_copy_task(RUN_ID, "node:1", time.time() + 1000)
    assert len(requeued) == 1 and failed == [] and finalized == []


def test_a_cancelled_run_stands_the_poll_down(poll_world):
    requeued, finalized, failed, _c, mp = poll_world
    run = runs.load_run(RUN_ID)
    assert run is not None
    runs.set_state(run, runs.RebuildState.CANCELLED)
    out = chunk_copy_task.poll_chunk_copy_task(RUN_ID, "node:1", time.time() + 1000)
    assert out == {"status": "stood_down"}
    assert requeued == [] and finalized == []


def test_beginning_a_copy_records_one_batch_so_maintenance_waits_for_it(poll_world):
    requeued, _fi, _fa, _c, mp = poll_world
    mp.setattr(copy_rebuild, "start_reindex", lambda run: "node:7")
    run = runs.load_run(RUN_ID)
    assert run is not None
    out = chunk_copy_task.begin_copy(run)
    assert out["status"] == "copying"
    reloaded = runs.load_run(RUN_ID)
    assert reloaded is not None and reloaded.total_batches == 1
    assert runs.done_batches(RUN_ID) < reloaded.total_batches
    assert requeued[0]["args"][:2] == [RUN_ID, "node:7"]


def test_a_reindex_that_cannot_start_fails_the_run(poll_world):
    from opensearchpy.exceptions import ConnectionError as OsConnectionError

    requeued, _fi, failed, _c, mp = poll_world

    def down(run: runs.RebuildRun) -> str:
        raise OsConnectionError("N/A", "down", Exception("down"))

    mp.setattr(copy_rebuild, "start_reindex", down)
    run = runs.load_run(RUN_ID)
    assert run is not None
    assert chunk_copy_task.begin_copy(run)["status"] == "failed"
    assert len(failed) == 1 and requeued == []
