"""A copy-mode rebuild against a REAL OpenSearch: vectors kept, nothing re-embedded (#1076 SQ-M).

Pending the wave run. The live index is built the way a pre-bundle index is (no final pipeline,
so no derived fields); the real ``begin_rebuild(kind="copy")``, ``_reindex`` and ``swap`` then
run on a throwaway topology. The recopy seam is a no-op that FAILS if called for a file, because
the copy must not re-embed anything that was not written during the run.
"""

from __future__ import annotations

import datetime
import os
import threading
import time
import uuid
from typing import Any

import pytest

from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.unit._rebuild_run_store import MemoryRunStore

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT, reason="No OpenSearch reachable (SKIP_OPENSEARCH): needs a cluster."
    ),
]

MODEL = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
FILES = {"a": ("es", 4), "b": ("en", 3)}
_COPY_DEADLINE_S = 120


def _vector(seed: int) -> list[float]:
    return [((seed * 31 + i * 7) % 97) / 97 + 0.01 for i in range(384)]


@pytest.fixture
def plane(monkeypatch: pytest.MonkeyPatch):
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.alias_swap import apply_alias_actions
    from app.services.search import chunk_index_topology as topology
    from app.services.search import chunk_rebuild
    from app.services.search import chunk_rebuild_run as runs
    from app.services.search.derived_fields import ensure_derived_fields_pipeline
    from app.services.search.index_admin import current_target_spec
    from app.services.search.index_schema import build_versioned_index_body

    client = get_opensearch_client()
    assert client is not None
    prefix = f"e2e-chunks-copy-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", prefix)
    monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", f"{prefix}-read")
    monkeypatch.setattr(topology, "bump_generation", lambda: 0)
    monkeypatch.setattr("app.services.chat.retrieval_cache.bump_corpus_version", lambda: None)
    monkeypatch.setattr(runs, "store", MemoryRunStore())
    monkeypatch.setattr(runs, "ACTIVE_KEY", f"{prefix}:active")
    monkeypatch.setattr(
        "app.services.search.settings_service.get_search_embedding_model", lambda: MODEL
    )

    ensure_derived_fields_pipeline()
    live = topology.versioned_index_name(1)
    body = build_versioned_index_body(current_target_spec(), created_at="2026-01-01T00:00:00")
    body["settings"]["index"].pop("final_pipeline")
    try:
        create_test_index(client, live, body)
        apply_alias_actions(client, topology.create_actions(live))
        old = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)).isoformat()
        for file_uuid, (language, chunks) in FILES.items():
            for n in range(chunks):
                client.index(
                    index=topology.write_alias(),
                    id=f"{file_uuid}_{n}",
                    body={
                        "file_uuid": file_uuid,
                        "chunk_index": n,
                        "language": language,
                        "content": f"texto {file_uuid} {n}",
                        "doc_type": "chunk",
                        "accessible_user_ids": [1],
                        "availability": "available",
                        "embedding_model": MODEL,
                        "indexed_at": old,
                        "embedding": _vector(ord(file_uuid) + n),
                    },
                )
        client.indices.refresh(index=live)
        yield client, topology, chunk_rebuild, runs, live
    finally:
        for name in topology.list_versioned_indices(client):
            delete_test_index(client, name)


def _begin_and_copy(chunk_rebuild: Any) -> Any:
    """Begin a copy run and wait (bounded) for its ``_reindex`` to finish."""
    from app.services.search import copy_rebuild
    from app.services.search.chunk_rebuild_run import RUN_KIND_COPY

    run = chunk_rebuild.begin_rebuild(
        model_name=MODEL,
        ml_model_id=None,
        previous_model_name=MODEL,
        previous_ml_model_id=None,
        triggered_by=None,
        kind=RUN_KIND_COPY,
    )
    task_id = copy_rebuild.start_reindex(run)
    deadline = time.monotonic() + _COPY_DEADLINE_S
    while True:
        progress = copy_rebuild.poll(task_id)
        if progress.state != copy_rebuild.CopyState.RUNNING:
            break
        assert time.monotonic() < deadline, "the _reindex did not finish"
        time.sleep(0.5)
    assert progress.state == copy_rebuild.CopyState.DONE, progress.detail
    return run


def _copy_and_swap(chunk_rebuild: Any) -> Any:
    run = _begin_and_copy(chunk_rebuild)

    def recopy(target: Any, uuids: list[str]) -> set[str]:
        raise AssertionError(f"a copy run re-embedded {uuids}")

    chunk_rebuild.swap(run, recopy)
    return run


def test_the_copy_keeps_every_vector_and_fills_the_new_fields(plane):
    client, topology, chunk_rebuild, _runs, live = plane
    run = _copy_and_swap(chunk_rebuild)

    assert topology.live_index(client) == run.target_index
    expected = sum(chunks for _lang, chunks in FILES.values())
    assert client.count(index=topology.read_alias())["count"] == expected
    for file_uuid, (language, chunks) in FILES.items():
        for n in range(chunks):
            old = client.get(index=live, id=f"{file_uuid}_{n}")["_source"]
            new = client.get(index=run.target_index, id=f"{file_uuid}_{n}")["_source"]
            assert new["embedding"] == old["embedding"]
            assert new["embedding_space"] == "default"
            assert ("content_es" in new) == (language == "es")


def test_the_copy_leaves_search_never_empty(plane):
    client, topology, chunk_rebuild, _runs, _live = plane
    stop = threading.Event()
    progress = threading.Condition()
    seen: list[int | str] = []

    def reader() -> None:
        while not stop.is_set():
            try:
                value: int | str = int(client.count(index=topology.read_alias())["count"])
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
        _copy_and_swap(chunk_rebuild)
        before = len(seen)
        with progress:
            assert progress.wait_for(lambda: len(seen) >= before + 2, timeout=30)
    finally:
        stop.set()
        thread.join(timeout=10)

    expected = sum(chunks for _lang, chunks in FILES.values())
    assert seen and all(v == expected for v in seen), f"search was empty or failed: {seen}"


def test_the_provenance_survey_stays_uniform_after_a_copy(plane):
    from app.services.search.embedding_provenance import survey_embedding_models

    client, topology, chunk_rebuild, _runs, _live = plane
    _copy_and_swap(chunk_rebuild)
    survey = survey_embedding_models(index_name=topology.read_alias())
    assert survey.verdict == "uniform", survey.describe()


def test_a_corrupted_vector_aborts_the_swap_and_keeps_the_live_index(plane):
    """The verify step is real: damage one vector in the target and the swap must refuse."""
    from app.services.search import chunk_rebuild_verify as verify

    client, topology, chunk_rebuild, runs, live = plane
    run = _begin_and_copy(chunk_rebuild)
    for n in range(4):
        client.update(
            index=run.target_index, id=f"a_{n}", body={"doc": {"embedding": _vector(999 + n)}}
        )
    for n in range(3):
        client.update(
            index=run.target_index, id=f"b_{n}", body={"doc": {"embedding": _vector(999 + n)}}
        )
    client.indices.refresh(index=run.target_index)
    assert verify.vector_mismatches(client, live, run.target_index, before_epoch=time.time()), (
        "the damage went unnoticed"
    )

    with pytest.raises(chunk_rebuild.RebuildVerificationError):
        chunk_rebuild.swap(run, lambda target, uuids: set())

    assert topology.live_index(client) == live
    assert runs.load_run(run.run_id).state == runs.RebuildState.FAILED.value
