"""The erasure receipt counts chunk documents in EVERY vector space (#978 SM-C).

The delete goes through ``transcript_chunks_all``; the measurer must not trust that alias, because
a retained copy of a tenant that moved space, a building target of a move in flight, or any index
of a named family that never joined the alias is exactly where a surviving document would hide.
A fake cluster resolves index patterns the way OpenSearch does and counts per concrete index.
"""

from __future__ import annotations

from fnmatch import fnmatch
from types import SimpleNamespace
from typing import Any

import pytest

from app.services.erasure_receipt import stores_external
from app.services.erasure_receipt.stores_external import _os_chunks

pytestmark = pytest.mark.unit


class _Cluster:
    def __init__(self, docs: dict[str, list[str]], all_alias: set[str]) -> None:
        self.docs = docs
        self.all_alias = all_alias
        self.queries: list[tuple[str, dict[str, Any]]] = []
        self.indices = SimpleNamespace(exists=self._exists, refresh=lambda index: None)

    def _resolve(self, pattern: str) -> list[str]:
        return [name for name in self.docs if fnmatch(name, pattern)]

    def _exists(self, index: str) -> bool:
        return bool(self._resolve(index))

    def count(self, index: str, body: dict[str, Any]) -> dict[str, int]:
        self.queries.append((index, body))
        wanted = set(body["query"]["terms"]["file_uuid"])
        return {
            "count": sum(1 for name in self._resolve(index) for u in self.docs[name] if u in wanted)
        }


def _scope() -> Any:
    return SimpleNamespace()


def _captured(uuids: list[str]) -> Any:
    return SimpleNamespace(file_uuids=uuids)


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> _Cluster:
    from app.core.config import settings

    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", "transcript_chunks")
    fake = _Cluster(
        {
            "transcript_chunks_v6_0001": ["a", "b"],
            "transcript_chunks__mpnet-768-w128-abc_0001": ["a"],
            "transcript_chunks__minilm-384-w128-def_0001": ["c"],
            "transcripts": ["a"],
        },
        all_alias={"transcript_chunks_v6_0001"},  # the named families never joined it
    )
    monkeypatch.setattr(stores_external, "_os_client", lambda: fake)
    return fake


def test_a_copy_in_a_named_space_that_the_delete_alias_does_not_reach_is_counted(cluster):
    assert _os_chunks(_scope(), _captured(["a"])) == 2


def test_every_space_and_a_retained_copy_are_summed(cluster):
    assert _os_chunks(_scope(), _captured(["a", "b", "c"])) == 4


def test_no_surviving_document_is_zero_and_an_unrelated_index_is_not_counted(cluster):
    assert _os_chunks(_scope(), _captured(["nobody"])) == 0


def test_the_count_is_batched_by_set_not_one_query_per_file(cluster):
    uuids = [f"file-{n}" for n in range(2500)]

    _os_chunks(_scope(), _captured(uuids))

    assert len(cluster.queries) == 3, "1000 + 1000 + 500 files, three counts"
    assert {index for index, _ in cluster.queries} == {"transcript_chunks*"}


def test_an_absent_family_reads_zero_not_an_error(monkeypatch):
    fake = _Cluster({}, set())
    monkeypatch.setattr(stores_external, "_os_client", lambda: fake)

    assert _os_chunks(_scope(), _captured(["a"])) == 0
