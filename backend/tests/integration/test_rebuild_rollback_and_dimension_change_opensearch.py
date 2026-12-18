"""Rebuild, swap and ROLLBACK, and a 384 -> 768 switch with search never empty (#1232 Lane A).

Against a REAL OpenSearch and Redis; pending the wave run. The real ``chunk_rebuild`` functions
run (``begin_rebuild``, ``swap``, ``rollback``) on a throwaway topology. Two seams are replaced,
each proven elsewhere: the corpus copier (a dict stands in for Postgres; the real one is
``tasks/chunk_rebuild_task.copy_files_into``) and the model activation (settings and the ML
Commons pipeline, ``test_model_switch.py``). The run record is the in-memory twin of the
Postgres store (``test_search_index_run_query_plans.py`` covers the table).
"""

from __future__ import annotations

import datetime
import os
import threading
import uuid
from typing import Any

import pytest

from tests.fixtures.chunks_plane import point_chunks_plane
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.unit.support._rebuild_run_store import MemoryRunStore

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): aliases and swaps need a cluster.",
    ),
]

OLD_MODEL = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
NEW_MODEL = "huggingface/sentence-transformers/all-mpnet-base-v2"

#: Stands in for Postgres, the source of truth a rebuild copies from.
SOURCE: dict[str, dict[str, Any]] = {
    "a": {"users": [1], "chunks": 3},
    "b": {"users": [1, 2], "chunks": 2},
}


def _docs(file_uuid: str, label: str, dimension: int) -> list[tuple[str, dict[str, Any]]]:
    facts = SOURCE[file_uuid]
    now = datetime.datetime.now(datetime.UTC).isoformat()
    return [
        (
            f"{file_uuid}_{n}",
            {
                "file_uuid": file_uuid,
                "chunk_index": n,
                "content": f"words of {file_uuid}",
                "accessible_user_ids": facts["users"],
                "availability": "available",
                "embedding_model": label,
                "indexed_at": now,
                "embedding": [0.1 + ((n + i) % 7) / 7 for i in range(dimension)],
            },
        )
        for n in range(facts["chunks"])
    ]


@pytest.fixture
def plane(monkeypatch: pytest.MonkeyPatch):
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.alias_swap import apply_alias_actions
    from app.services.search import chunk_index_topology as topology
    from app.services.search import chunk_rebuild
    from app.services.search import chunk_rebuild_run as runs
    from app.services.search.index_admin import create_versioned_index
    from app.services.search.index_admin import current_target_spec

    client = get_opensearch_client()
    assert client is not None, "the integration marker promised a reachable cluster"
    prefix = f"e2e-chunks-rb-{uuid.uuid4().hex[:8]}"
    point_chunks_plane(monkeypatch, prefix, read=f"{prefix}-read")
    monkeypatch.setattr(topology, "bump_generation", lambda: 0)
    monkeypatch.setattr("app.services.chat.retrieval_cache.bump_corpus_version", lambda: None)
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    monkeypatch.setattr(runs, "ACTIVE_KEY", f"{prefix}:active")
    activated: list[str] = []
    monkeypatch.setattr(chunk_rebuild, "_activate", lambda name, _ml: activated.append(name))
    monkeypatch.setattr(
        "app.services.search.settings_service.get_search_embedding_model", lambda: OLD_MODEL
    )

    live = topology.versioned_index_name(1)
    live_spec = current_target_spec()
    create_versioned_index(live, live_spec)
    # What the write path stamps in this space: the spec's model for an app provider, the catalog
    # name only for the opensearch pipeline. A rolled-back document is re-stamped the same way.
    old_label = runs.provenance_label(OLD_MODEL, live_spec)
    apply_alias_actions(client, topology.create_actions(live))
    for file_uuid in SOURCE:
        for doc_id, body in _docs(file_uuid, old_label, 384):
            client.index(index=topology.write_alias(), id=doc_id, body=body)
    client.indices.refresh(index=live)

    def recopy(target: Any, uuids: list[str]) -> set[str]:
        gone = {u for u in uuids if u not in SOURCE}
        for file_uuid in uuids:
            client.delete_by_query(
                index=target.index, body={"query": {"term": {"file_uuid": file_uuid}}}, refresh=True
            )
            if file_uuid in SOURCE:
                for doc_id, body in _docs(file_uuid, target.provenance, target.spec.dimension):
                    client.index(index=target.index, id=doc_id, body=body)
        client.indices.refresh(index=target.index)
        return gone

    try:
        yield client, topology, chunk_rebuild, runs, live, recopy, activated, old_label
    finally:
        SOURCE.pop("c", None)
        for name in topology.list_versioned_indices(client):
            delete_test_index(client, name)


def _rebuild_and_swap(chunk_rebuild: Any, recopy: Any) -> Any:
    run = chunk_rebuild.begin_rebuild(
        model_name=NEW_MODEL,
        ml_model_id=None,
        previous_model_name=OLD_MODEL,
        previous_ml_model_id=None,
        triggered_by=None,
    )
    recopy(run.target(), sorted(SOURCE))  # the build batches
    chunk_rebuild.swap(run, recopy)
    return run


def test_a_rollback_returns_reads_to_the_old_index_with_writes_made_after_the_swap(plane):
    from app.services.search.embedding_provenance import survey_embedding_models

    client, topology, chunk_rebuild, runs, live, recopy, activated, old_label = plane
    run = _rebuild_and_swap(chunk_rebuild, recopy)
    assert topology.live_index(client) == run.target_index
    assert activated == [NEW_MODEL]

    # An ordinary write after the swap lands only in the new live index, and is marked.
    SOURCE["c"] = {"users": [3], "chunks": 1}
    runs.mark_dirty({"c"})
    for doc_id, body in _docs("c", NEW_MODEL, 768):
        client.index(index=topology.write_alias(), id=doc_id, body=body, refresh=True)
    assert not client.exists(index=live, id="c_0")

    chunk_rebuild.rollback(runs.load_run(run.run_id), recopy)

    assert topology.live_index(client) == live
    assert activated == [NEW_MODEL, OLD_MODEL]
    assert client.exists(index=live, id="c_0"), "the write made after the swap was lost"
    assert client.get(index=live, id="c_0")["_source"]["embedding_model"] == old_label
    assert not client.indices.exists(index=run.target_index), "the rolled-back index remains"
    survey = survey_embedding_models(index_name=topology.read_alias())
    assert survey.verdict == "uniform", survey.describe()
    assert runs.load_run(run.run_id).state == runs.RebuildState.ROLLED_BACK.value


def test_a_384_to_768_switch_never_leaves_search_empty(plane):
    client, topology, chunk_rebuild, _runs, _live, recopy, _activated, _label = plane
    stop = threading.Event()
    progress = threading.Condition()
    seen: list[int | str] = []
    query = {"query": {"terms": {"file_uuid": sorted(SOURCE)}}}

    def reader() -> None:
        while not stop.is_set():
            try:
                value: int | str = int(
                    client.count(index=topology.read_alias(), body=query)["count"]
                )
            except Exception as exc:  # recorded, asserted below
                value = type(exc).__name__
            with progress:
                seen.append(value)
                progress.notify_all()
            stop.wait(0.2)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        with progress:
            assert progress.wait_for(lambda: len(seen) >= 2, timeout=30)
        run = _rebuild_and_swap(chunk_rebuild, recopy)
        before = len(seen)
        with progress:
            assert progress.wait_for(lambda: len(seen) >= before + 2, timeout=30)
    finally:
        stop.set()
        thread.join(timeout=10)

    expected = sum(f["chunks"] for f in SOURCE.values())
    assert seen and all(v == expected for v in seen), f"search was empty or failed: {seen}"
    mapping = client.indices.get_mapping(index=run.target_index)
    assert mapping[run.target_index]["mappings"]["properties"]["embedding"]["dimension"] == 768
    assert topology.live_index(client) == run.target_index
