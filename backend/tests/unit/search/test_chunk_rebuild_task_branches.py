"""Chunk-rebuild task branches the body tests leave out: the copier, partial batches, stand-downs."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import cast

import pytest
from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

from app.services.search import chunk_rebuild
from app.services.search import chunk_rebuild_run as runs
from app.services.search import indexing_service
from app.services.search import search_task_queries
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.chunking_settings import ChunkParams
from app.tasks.search import chunk_copy_task
from app.tasks.search import chunk_rebuild_task as task_module
from tests.unit.support._tenant_move_world import a_run
from tests.unit.support._tenant_move_world import build_world
from tests.unit.support._tenant_move_world import patch_structure_lock

pytestmark = pytest.mark.unit

_TARGET = cast(ChunkIndexTarget, object())


@pytest.fixture
def world(monkeypatch):
    return build_world(monkeypatch)


@pytest.fixture
def lock(monkeypatch):
    return patch_structure_lock(monkeypatch, task_module)


@pytest.fixture
def finalize_sent(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        task_module.finalize_chunk_rebuild_task, "delay", lambda *a, **k: calls.append(a)
    )
    return calls


def _rebuild(world, **overrides):
    values = {"run_id": "rebuild-1", "kind": runs.RUN_KIND_REBUILD, "organization_id": None}
    values.update(overrides)
    return a_run(world, **values)


class _Indexer:
    instances: list[_Indexer] = []

    def __init__(self, target_index=None):
        self.target = target_index
        self.deleted: list[str] = []
        _Indexer.instances.append(self)

    def delete_transcript_chunks(self, file_uuid):
        self.deleted.append(file_uuid)


@pytest.fixture
def copier(monkeypatch):
    _Indexer.instances = []
    state = SimpleNamespace(rows=[], page=[], indexed=[])

    @contextmanager
    def scope():
        yield object()

    monkeypatch.setattr(task_module, "session_scope", scope)
    monkeypatch.setattr(search_task_queries, "completed_files_by_uuid", lambda _db, _u: state.rows)
    monkeypatch.setattr(indexing_service, "TranscriptIndexingService", _Indexer)
    monkeypatch.setattr(task_module, "_load_by_ids", lambda ids: state.page)
    monkeypatch.setattr(
        task_module,
        "_index_metadata",
        lambda target, uuid_, meta, chunking=None: state.indexed.append((uuid_, chunking)),
    )
    return state


def test_the_copier_deletes_files_postgres_no_longer_has_and_reports_them(copier):
    copier.rows = [(1, "kept")]
    copier.page = [("kept", {"user_id": 1})]

    gone = task_module.copy_files_into(_TARGET, ["kept", "z-gone", "a-gone"])

    assert gone == {"z-gone", "a-gone"}
    assert _Indexer.instances[0].deleted == ["a-gone", "z-gone"], "deleted in sorted order"
    assert [u for u, _c in copier.indexed] == ["kept"]


def test_the_copier_removes_a_file_whose_metadata_cannot_be_loaded(copier):
    copier.rows = [(1, "u1")]
    copier.page = [("u1", None)]

    gone = task_module.copy_files_into(_TARGET, ["u1"])

    assert gone == set()
    assert _Indexer.instances[0].deleted == ["u1"]
    assert copier.indexed == []


def test_the_copier_passes_the_runs_chunking_to_every_file(copier):
    params = ChunkParams(target_words=120, overlap_words=20)
    copier.rows = [(1, "a"), (2, "b")]
    copier.page = [("a", {"user_id": 1}), ("b", {"user_id": 1})]

    task_module.copy_files_into(_TARGET, ["a", "b"], params)

    assert copier.indexed == [("a", params), ("b", params)]


def test_a_run_without_recorded_chunking_lets_batches_resolve_it_themselves(world):
    assert task_module._run_chunking(_rebuild(world, chunking=None)) is None


def test_a_recorded_chunking_is_rebuilt_exactly(world):
    recorded = {"target_words": {"value": "150"}, "overlap_words": {"value": 30}}

    params = task_module._run_chunking(_rebuild(world, chunking=recorded))

    assert params is not None
    assert (params.target_words, params.overlap_words) == (150, 30)


def test_a_batch_that_is_not_the_last_does_not_start_the_swap(world, finalize_sent, monkeypatch):
    run = _rebuild(world, total_batches=3)
    runs.reset_batch_count(run.run_id)
    monkeypatch.setattr(task_module, "_load_by_ids", lambda ids: [("u", {"x": 1})])
    monkeypatch.setattr(task_module, "_index_metadata", lambda *a, **k: None)

    result = task_module.chunk_rebuild_batch_task.run(run.run_id, [1])

    assert result == {"status": "copied", "files": 1, "failed": 0}
    assert finalize_sent == []


def test_an_empty_batch_copies_nothing_and_still_counts_as_done(world, finalize_sent, monkeypatch):
    run = _rebuild(world, total_batches=1)
    runs.reset_batch_count(run.run_id)
    monkeypatch.setattr(task_module, "_load_by_ids", lambda ids: [])

    result = task_module.chunk_rebuild_batch_task.run(run.run_id, [])

    assert result == {"status": "copied", "files": 0, "failed": 0}
    assert finalize_sent == [(run.run_id,)]


def test_a_batch_of_a_tenant_move_run_stands_down(world, finalize_sent, monkeypatch):
    run = a_run(world)  # kind tenant_move, building, holds the slot
    monkeypatch.setattr(task_module, "_load_by_ids", lambda ids: pytest.fail("must not load"))

    assert task_module.chunk_rebuild_batch_task.run(run.run_id, [1]) == {"status": "stood_down"}


def test_a_batch_of_a_run_that_already_swapped_stands_down(world, finalize_sent, monkeypatch):
    run = _rebuild(world, state=runs.RebuildState.SWAPPED.value)
    monkeypatch.setattr(task_module, "_load_by_ids", lambda ids: pytest.fail("must not load"))

    assert task_module.chunk_rebuild_batch_task.run(run.run_id, [1]) == {"status": "stood_down"}


def test_finalize_fails_the_run_when_the_cluster_errors_during_the_swap(world, lock, monkeypatch):
    run = _rebuild(world)
    failed: list[str] = []

    def down(r, recopy):
        raise OpenSearchConnectionError("N/A", "refused", None)

    monkeypatch.setattr(chunk_rebuild, "swap", down)
    monkeypatch.setattr(chunk_rebuild, "fail", lambda r, sentence: failed.append(sentence))

    result = task_module.finalize_chunk_rebuild_task.run(run.run_id)

    assert result == {"status": "failed", "reason": "ConnectionError"}
    assert failed == ["The rebuilt index failed verification."]


def test_a_copy_start_hands_over_to_the_copy_task_and_pages_no_batches(world, lock, monkeypatch):
    run = _rebuild(world, kind=runs.RUN_KIND_COPY)
    monkeypatch.setattr(
        "app.services.search.chunk_index_migration.migrate_legacy_index", lambda: False
    )
    monkeypatch.setattr(
        "app.services.search.settings_service.get_search_embedding_model", lambda: "old"
    )
    monkeypatch.setattr(chunk_rebuild, "begin_rebuild", lambda **kw: run)
    monkeypatch.setattr(
        chunk_copy_task, "begin_copy", lambda r: {"status": "copying", "run": r.run_id}
    )
    monkeypatch.setattr(
        task_module, "_corpus_bounds", lambda: pytest.fail("a copy has no corpus pages")
    )

    result = task_module.start_chunk_rebuild_task.run("m", None, 1, kind=runs.RUN_KIND_COPY)

    assert result == {"status": "copying", "run": run.run_id}
