"""Where a document's vector comes from at write time, for every plane (#1232).

``opensearch`` provider: the bulk action names the ``text_embedding`` ingest pipeline and
OpenSearch fills ``embedding`` (today's behaviour). App providers: :func:`attach_vectors`
embeds each document's ``embedding_text`` (the field the pipeline's ``field_map`` reads) and
the action names NO pipeline. The chunk, digest and summary planes all write through
``BulkIndexMixin``, which calls these two functions, so the bulk paths are not forked.

A provider failure raises ``EmbeddingProviderError`` (a ``SearchIndexError``) before anything
is written, so the index task fails and is re-driven by the retry and sweep machinery rather
than reporting success without vectors (#495).
"""

from __future__ import annotations

from typing import Any

from app.core.config import settings
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.factory import get_embedding_provider as _active_provider


def get_embedding_provider() -> EmbeddingProvider:
    """The active provider (indirection so tests patch it where it is looked up)."""
    return _active_provider()


def ingest_pipeline(use_neural: bool) -> str | None:
    """The ingest pipeline a bulk action must name, or ``None``."""
    if use_neural and get_embedding_provider().server_side:
        return settings.OPENSEARCH_NEURAL_PIPELINE
    return None


def attach_vectors(documents: list[dict[str, Any]], use_neural: bool) -> None:
    """Embed ``documents`` in place when an app provider is active (one provider call).

    Raises:
        EmbeddingProviderError: The provider could not embed the batch.
    """
    if not use_neural or not documents:
        return
    provider = get_embedding_provider()
    if provider.server_side:
        return
    texts = [str(d.get("embedding_text") or d.get("content") or "") for d in documents]
    for document, vector in zip(documents, provider.embed_documents(texts), strict=True):
        document["embedding"] = vector


def app_index_embedding() -> tuple[bool, str] | None:
    """``(use_neural, provenance)`` under an app provider, or ``None`` under ``opensearch``.

    ``None`` leaves the caller on the pipeline path, whose label is resolved by the pipeline
    check (``"neural"`` = unknown, #437). An app provider stamps its spec's model.
    """
    provider = get_embedding_provider()
    if provider.server_side:
        return None
    return settings.OPENSEARCH_NEURAL_SEARCH_ENABLED, provider.spec.model
