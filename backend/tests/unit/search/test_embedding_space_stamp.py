"""Every chunk-plane bulk write stamps ``embedding_space`` (one default space until #978 SM-B)."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from app.services.search.embedding_space import DEFAULT_EMBEDDING_SPACE
from app.services.search.embedding_space import stamp_embedding_space
from app.services.search.indexing import bulk as bulk_module


def test_a_document_without_a_space_gets_the_default():
    docs: list[dict[str, Any]] = [{"a": 1}, {"embedding_space": "other"}]
    stamp_embedding_space(docs)
    assert [d["embedding_space"] for d in docs] == [DEFAULT_EMBEDDING_SPACE, "other"]


class _Writer(bulk_module.BulkIndexMixin):
    target_index = None

    def _bulk_index_name(self, organization_id: int | None) -> str:
        return "idx"


@pytest.fixture
def bulk_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[Any]]:
    calls: list[list[Any]] = []
    client = MagicMock()
    client.bulk = MagicMock()
    monkeypatch.setattr(bulk_module._client, "opensearch_client", client)

    def record(fn: Any, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["body"])
        return {}

    monkeypatch.setattr(bulk_module, "call_idempotent_write", record)
    monkeypatch.setattr(bulk_module.vectors, "attach_vectors", lambda *a, **k: None)
    monkeypatch.setattr(bulk_module.vectors, "ingest_pipeline", lambda *a, **k: None)
    monkeypatch.setattr(_Writer, "_before_bulk_write", lambda self, docs: None)
    return calls


def test_the_chunk_bulk_path_stamps_the_space(bulk_calls):
    chunks = [{"file_uuid": "u", "chunk_index": 0, "content": "x"}]
    _Writer()._bulk_index_chunks(chunks)
    sent = bulk_calls[0][1]
    assert sent["embedding_space"] == DEFAULT_EMBEDDING_SPACE


def test_the_id_addressed_bulk_path_stamps_the_space(bulk_calls):
    docs = [("u_digest_0", {"file_uuid": "u", "content": "x"})]
    _Writer()._bulk_index_documents(docs, use_neural_pipeline=False)
    assert bulk_calls[0][1]["embedding_space"] == DEFAULT_EMBEDDING_SPACE


def test_a_named_family_stamps_its_own_space_key_and_never_overwrites_one_already_set():
    docs: list[dict[str, Any]] = [{"a": 1}, {"embedding_space": "carried"}]

    stamp_embedding_space(docs, "mpnet-768-w128-abcd1234")

    assert [d["embedding_space"] for d in docs] == ["mpnet-768-w128-abcd1234", "carried"]
