"""A stale chunk index starts a REBUILD; nothing deletes it (#1232 Lane A).

``reindex_index_ops._check_and_recreate_stale_index`` used to delete the whole chunks index
and recreate it with the new mapping, leaving search empty or partial until every owner's
files were re-embedded. It now queues a rebuild into a new versioned index with the current
model; the live index keeps answering until the alias swap. Topology, run slot and task are
stubbed; no index is touched.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.search import chunk_index_topology as topology
from app.services.search import chunk_rebuild_run
from app.services.search import settings_service
from app.services.search.index_schema import _INDEX_VERSION
from app.tasks.search import chunk_rebuild_task
from app.tasks.search import reindex_index_ops

LIVE = "transcript_chunks_v6_0001"


class _RecordingTask:
    """Records ``.delay`` calls instead of queueing a rebuild."""

    def __init__(self) -> None:
        self.dispatches: list[dict[str, Any]] = []

    def delay(self, **kwargs: Any) -> None:
        self.dispatches.append(kwargs)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"meta": {}, "active": None}
    task = _RecordingTask()
    monkeypatch.setattr(topology, "live_index", lambda client=None: LIVE)
    monkeypatch.setattr(topology, "index_meta", lambda index, client=None: state["meta"])
    monkeypatch.setattr(chunk_rebuild_run, "active_run_id", lambda: state["active"])
    monkeypatch.setattr(settings_service, "get_search_embedding_model", lambda: "model-a")
    monkeypatch.setattr(reindex_index_ops.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    monkeypatch.setattr(chunk_rebuild_task, "start_chunk_rebuild_task", task)
    state["task"] = task
    return state


def test_a_stale_index_queues_a_rebuild_with_the_current_model(world: dict[str, Any]):
    world["meta"] = {"version": _INDEX_VERSION - 1}
    reindex_index_ops._check_and_recreate_stale_index()
    assert world["task"].dispatches == [
        {"model_name": "model-a", "ml_model_id": None, "triggered_by": None}
    ]


def test_an_index_without_meta_is_left_alone(world: dict[str, Any]):
    reindex_index_ops._check_and_recreate_stale_index()
    assert world["task"].dispatches == []


def test_a_current_index_is_left_alone(world: dict[str, Any]):
    world["meta"] = {"version": _INDEX_VERSION}
    reindex_index_ops._check_and_recreate_stale_index()
    assert world["task"].dispatches == []


def test_a_rebuild_already_running_is_not_started_twice(world: dict[str, Any]):
    world["meta"] = {"version": _INDEX_VERSION - 1}
    world["active"] = "run-1"
    reindex_index_ops._check_and_recreate_stale_index()
    assert world["task"].dispatches == []
