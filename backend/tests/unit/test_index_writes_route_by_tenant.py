"""A tenant's documents are written into its own space's family, embedded by its model (#978 SM-B).

The tenant of a document is its ``organization_id`` stamp. Org 1 is on MiniLM in the original
family; org 2 is on mpnet in a named family. Deletes, counts and prunes go through the global
rewrite alias so no copy of a file survives in a space it is not read from.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.services.embeddings.types import EmbeddingProviderError
from app.services.search import chunk_index_topology as topology
from app.services.search import space_routing
from app.services.search.indexing.bulk import BulkIndexMixin
from app.services.search.indexing_service import TranscriptIndexingService
from tests.fixtures.indexing_client import bind_indexing_client
from tests.fixtures.space_handles import install_two_tenant_world

pytestmark = pytest.mark.unit


class _Cluster:
    def __init__(self) -> None:
        self.bulks: list[list[Any]] = []
        self.deletes: list[dict[str, Any]] = []
        self.counts: list[str] = []

    def bulk(self, body: list[Any], refresh: bool = False, **_: Any) -> dict[str, Any]:
        self.bulks.append(body)
        return {"errors": False, "items": []}

    def delete_by_query(self, index: str, body: Any, **_: Any) -> dict[str, Any]:
        self.deletes.append({"index": index, "body": body})
        return {"deleted": 0, "failures": []}

    def count(self, index: str, body: Any) -> dict[str, Any]:
        self.counts.append(index)
        return {"count": 0}

    class indices:
        @staticmethod
        def exists(index: str) -> bool:
            return True

        @staticmethod
        def refresh(index: str) -> None:
            return None


@pytest.fixture
def world(monkeypatch):
    cluster = _Cluster()
    bind_indexing_client(monkeypatch, cluster)
    tenants = install_two_tenant_world(monkeypatch)
    monkeypatch.setattr("app.services.search.indexing.bulk.resolve", space_routing.resolve)
    monkeypatch.setattr(BulkIndexMixin, "_before_bulk_write", lambda self, documents: None)
    tenants.cluster = cluster
    return tenants


def _chunks(organization_id: int | None, n: int = 2) -> list[dict[str, Any]]:
    stamp = {} if organization_id is None else {"organization_id": organization_id}
    return [
        {"file_uuid": "f-1", "chunk_index": i, "content": "c", "embedding_text": "t", **stamp}
        for i in range(n)
    ]


def _actions_and_docs(cluster: _Cluster) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    body = cluster.bulks[-1]
    return list(zip(body[0::2], body[1::2], strict=True))


def test_an_org_on_a_named_space_is_written_there_with_its_models_vectors(world):
    BulkIndexMixin()._bulk_index_chunks(_chunks(2), use_neural_pipeline=True)

    pairs = _actions_and_docs(world.cluster)
    assert {a["index"]["_index"] for a, _ in pairs} == {f"transcript_chunks__{world.mpnet_key}"}
    assert {tuple(d["embedding"]) for _, d in pairs} == {(9.0, 9.0)}
    assert {d["embedding_space"] for _, d in pairs} == {world.mpnet_key}


def test_a_tenant_on_the_original_family_keeps_the_historical_alias_and_stamp(world):
    BulkIndexMixin()._bulk_index_chunks(_chunks(1), use_neural_pipeline=True)
    BulkIndexMixin()._bulk_index_chunks(_chunks(None), use_neural_pipeline=True)

    assert len(world.cluster.bulks) == 2
    pairs = [
        pair for bulk in world.cluster.bulks for pair in zip(bulk[0::2], bulk[1::2], strict=True)
    ]
    assert {a["index"]["_index"] for a, _ in pairs} == {"transcript_chunks"}
    assert {tuple(d["embedding"]) for _, d in pairs} == {(0.1, 0.2, 0.3)}
    assert {d["embedding_space"] for _, d in pairs} == {"default"}


def test_digest_and_summary_documents_follow_the_same_routing(world):
    documents = [("f-1_digest_0", {**_chunks(2, 1)[0], "content": "d"})]

    BulkIndexMixin()._bulk_index_documents(documents, use_neural_pipeline=True)

    ((action, doc),) = _actions_and_docs(world.cluster)
    assert action["index"]["_index"] == f"transcript_chunks__{world.mpnet_key}"
    assert tuple(doc["embedding"]) == (9.0, 9.0)


def test_a_space_that_cannot_embed_refuses_the_write_instead_of_using_another_model(
    world, monkeypatch
):
    from app.services.embeddings import registry

    monkeypatch.setattr(registry, "mismatched_spaces", lambda: {world.mpnet_key: "not_served"})

    with pytest.raises(EmbeddingProviderError):
        BulkIndexMixin()._bulk_index_chunks(_chunks(2), use_neural_pipeline=True)

    assert world.cluster.bulks == [], "nothing may be written into a space we cannot embed for"
    assert world.providers["sentence-transformers/all-MiniLM-L6-v2"].queries == []


def test_deletes_and_counts_reach_every_space_through_the_rewrite_alias(world):
    service = TranscriptIndexingService()

    service.delete_transcript_chunks("f-1")
    service.count_file_documents("f-1")

    assert [d["index"] for d in world.cluster.deletes] == ["transcript_chunks_all"]
    assert world.cluster.counts == ["transcript_chunks_all"]


def test_the_orphan_probe_names_the_tenants_family(world, monkeypatch):
    asked: list[str | None] = []

    def _cached_write_index(space_key: str | None = None) -> str:
        asked.append(space_key)
        return "x"

    monkeypatch.setattr(topology, "cached_write_index", _cached_write_index)
    service = TranscriptIndexingService()

    service._probe_index_name(2)
    service._probe_index_name(1)

    assert asked == [world.mpnet_key, None]
