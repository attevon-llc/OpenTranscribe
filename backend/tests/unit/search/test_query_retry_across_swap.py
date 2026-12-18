"""A chunk-plane read that straddles an alias swap is answered again, once (#1232 Lane A).

The query is embedded in the live space before it is sent; a swap in between makes it land on
an index of another space (a 400 that callers degrade to BM25 or empty, or wrong neighbours).
The generation counter tells: read before and after, a change means "answer again".
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from app.services.search import chunk_index_topology as topology


def _generations(monkeypatch: pytest.MonkeyPatch, *values: int | None) -> None:
    seq: Iterator[int | None] = iter(values)
    monkeypatch.setattr(topology, "current_generation", lambda: next(seq))


def test_a_read_that_straddles_a_swap_is_answered_again_in_the_new_space(monkeypatch):
    _generations(monkeypatch, 4, 5, 5)
    answers = iter(["empty: the old model's query met the new index", "hits from the new index"])
    calls: list[int] = []

    def read() -> str:
        calls.append(1)
        return next(answers)

    assert topology.across_swap(read) == "hits from the new index"
    assert len(calls) == 2


def test_a_read_with_no_swap_runs_once(monkeypatch):
    _generations(monkeypatch, 4, 4)
    calls: list[int] = []

    def read() -> str:
        calls.append(1)
        return "hits"

    assert topology.across_swap(read) == "hits"
    assert calls == [1]


def test_a_failure_during_a_swap_is_retried(monkeypatch):
    _generations(monkeypatch, 4, 5, 5)
    attempts: list[int] = []

    def read() -> str:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("dimension mismatch")
        return "hits"

    assert topology.across_swap(read) == "hits"


def test_a_failure_without_a_swap_propagates(monkeypatch):
    _generations(monkeypatch, 4, 4)

    def read() -> str:
        raise RuntimeError("cluster down")

    with pytest.raises(RuntimeError, match="cluster down"):
        topology.across_swap(read)


def test_no_retry_when_redis_cannot_say(monkeypatch):
    _generations(monkeypatch, None, None)
    calls: list[int] = []

    def read() -> int:
        calls.append(1)
        return len(calls)

    assert topology.across_swap(read) == 1


@pytest.mark.parametrize(
    ("module", "name"),
    [
        ("app.services.search.hybrid_search_service", "HybridSearchService.search"),
        ("app.services.search.chunk_retrieval", "retrieve_chunks"),
        ("app.services.search.chunk_retrieval", "retrieve_digests"),
        ("app.services.search.summary_plane_search", "search_summary_plane"),
    ],
)
def test_every_chunk_plane_read_entry_point_is_retried_across_a_swap(module: str, name: str):
    import importlib

    target: object = importlib.import_module(module)
    for part in name.split("."):
        target = getattr(target, part)
    wrapped = getattr(target, "__wrapped__", None)
    assert getattr(wrapped, "__qualname__", None) == name, f"{name} is not retried across a swap"
