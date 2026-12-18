"""App-side embedding writes vectors, not a pipeline, on every plane (#1232, plan 2.3).

With ``SEARCH_EMBEDDING_PROVIDER=remote`` each bulk document must carry ``embedding``
computed from its ``embedding_text`` and the action must name NO ``pipeline``: the ingest
pipeline would re-embed with the ML Commons model (or fail when none is deployed). The chunk
plane writes through ``_bulk_index_chunks``; the digest and summary planes share
``_bulk_index_documents``. The default ``opensearch`` provider is pinned too, unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.services.embeddings.opensearch_adapter import OpenSearchEmbeddingProvider
from app.services.embeddings.types import EmbeddingProviderError
from app.services.embeddings.types import EmbeddingSpec
from app.services.embeddings.types import ProviderHealth
from app.services.search.indexing import vectors
from app.services.search.indexing.bulk import BulkIndexMixin

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _legacy_opensearch_provider(monkeypatch):
    """This module pins the legacy ML Commons path; the shipped default is now ``remote``."""
    from app.core.config import settings as _settings

    monkeypatch.setattr(_settings, "SEARCH_EMBEDDING_PROVIDER", "opensearch")


_SPEC = EmbeddingSpec(
    model="sentence-transformers/all-MiniLM-L6-v2",
    revision="abc123",
    dimension=3,
    window_tokens=128,
    space_type="cosinesimil",
    provider="remote",
)


class _AppProvider:
    server_side = False
    spec = _SPEC

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.batches: list[list[str]] = []

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if self.fail:
            raise EmbeddingProviderError("503 from embedding server", reason="http_503")
        self.batches.append(list(texts))
        return [[float(len(t)), 0.0, 1.0] for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, detail="fake")


class _BulkClient:
    def __init__(self) -> None:
        self.bodies: list[list[Any]] = []

    def bulk(self, body: list[Any], refresh: bool = False, **_: Any) -> dict[str, Any]:
        self.bodies.append(body)
        return {"errors": False, "items": []}


def _chunks(n: int) -> list[dict[str, Any]]:
    return [
        {
            "file_uuid": "f-1",
            "chunk_index": i,
            "content": f"chunk {i}",
            "embedding_text": f"Title | chunk text {i}",
        }
        for i in range(n)
    ]


def _pairs(body: list[Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    return list(zip(body[0::2], body[1::2], strict=True))


@pytest.fixture
def client() -> Any:
    fake = _BulkClient()
    with patch("app.services.opensearch_service.client.opensearch_client", fake):
        yield fake


def test_chunk_plane_sends_vectors_and_no_pipeline(client: _BulkClient) -> None:
    provider = _AppProvider()
    with patch.object(vectors, "get_embedding_provider", return_value=provider):
        indexed = BulkIndexMixin()._bulk_index_chunks(_chunks(3), use_neural_pipeline=True)

    assert indexed == 3
    pairs = _pairs(client.bodies[0])
    assert len(pairs) == 3
    for action, doc in pairs:
        assert "pipeline" not in action["index"]
        assert doc["embedding"] == [float(len(doc["embedding_text"])), 0.0, 1.0]
    # Embedded from embedding_text, the field the ingest pipeline maps, not content.
    assert provider.batches == [[f"Title | chunk text {i}" for i in range(3)]]


@pytest.mark.parametrize("plane", ["digest", "summary"])
def test_document_planes_send_vectors_and_no_pipeline(client: _BulkClient, plane: str) -> None:
    documents = [
        (f"f-1_{plane}_{i}", {"content": "x", "embedding_text": f"{plane} section {i}"})
        for i in range(2)
    ]
    with patch.object(vectors, "get_embedding_provider", return_value=_AppProvider()):
        written = BulkIndexMixin()._bulk_index_documents(documents, use_neural_pipeline=True)

    assert written == 2
    pairs = _pairs(client.bodies[0])
    assert len(pairs) == 2
    for action, doc in pairs:
        assert "pipeline" not in action["index"]
        assert len(doc["embedding"]) == 3


def test_index_stamp_is_the_provider_model() -> None:
    with (
        patch.object(vectors, "get_embedding_provider", return_value=_AppProvider()),
        patch.object(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True),
    ):
        resolved = vectors.app_index_embedding(None, None)

    assert resolved == (True, _SPEC.model)


def test_opensearch_provider_leaves_the_stamp_to_the_pipeline_check() -> None:
    with patch.object(
        vectors, "get_embedding_provider", return_value=OpenSearchEmbeddingProvider(_SPEC)
    ):
        assert vectors.app_index_embedding(None, None) is None


def test_provider_outage_fails_the_write_instead_of_indexing_without_vectors(
    client: _BulkClient,
) -> None:
    with (
        patch.object(vectors, "get_embedding_provider", return_value=_AppProvider(fail=True)),
        pytest.raises(EmbeddingProviderError),
    ):
        BulkIndexMixin()._bulk_index_chunks(_chunks(2), use_neural_pipeline=True)

    assert client.bodies == []


def test_opensearch_provider_keeps_the_ingest_pipeline(client: _BulkClient) -> None:
    provider = OpenSearchEmbeddingProvider(_SPEC)
    with patch.object(vectors, "get_embedding_provider", return_value=provider):
        BulkIndexMixin()._bulk_index_chunks(_chunks(2), use_neural_pipeline=True)

    pairs = _pairs(client.bodies[0])
    assert len(pairs) == 2
    for action, doc in pairs:
        assert action["index"]["pipeline"] == settings.OPENSEARCH_NEURAL_PIPELINE
        assert "embedding" not in doc


def test_text_only_mode_embeds_nothing(client: _BulkClient) -> None:
    provider = _AppProvider()
    with patch.object(vectors, "get_embedding_provider", return_value=provider):
        BulkIndexMixin()._bulk_index_chunks(_chunks(2), use_neural_pipeline=False)

    pairs = _pairs(client.bodies[0])
    assert len(pairs) == 2
    for action, doc in pairs:
        assert "pipeline" not in action["index"]
        assert "embedding" not in doc
    assert provider.batches == []
