"""Where a document's vector comes from at write time, for every plane (#1232).

``opensearch`` provider: the bulk action names the ``text_embedding`` ingest pipeline and
OpenSearch fills ``embedding`` (today's behaviour). App providers: :func:`attach_vectors`
embeds each document's ``embedding_text`` (the field the pipeline's ``field_map`` reads) and
the action names NO pipeline. Whose provider: a rebuild target's, else the one of the TENANT's
vector space (``space_routing``), and a space whose served model failed its check (or has no
provider) refuses the write rather than put another model's vectors into its index. The chunk, digest and summary planes all write through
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
from app.services.embeddings.factory import provider_for_spec
from app.services.embeddings.types import EmbeddingProviderError
from app.services.search.chunk_index_topology import ChunkIndexTarget
from app.services.search.space_routing import resolve


def get_embedding_provider() -> EmbeddingProvider:
    """The active provider (indirection so tests patch it where it is looked up)."""
    return _active_provider()


def _provider_for(
    target: ChunkIndexTarget | None, organization_id: int | None
) -> EmbeddingProvider:
    """The provider that produces ``target``'s spec (a rebuild), else the tenant space's.

    Raises:
        EmbeddingProviderError: The tenant's space cannot embed (failed served-model check, no
            provider). The index task fails and is re-driven; nothing is written.
    """
    if target is not None:
        return provider_for_spec(target.spec)
    space = resolve(organization_id)
    if space.family is None and space.mismatch is None:
        return get_embedding_provider()
    if space.provider is None or space.mismatch is not None:
        raise EmbeddingProviderError(
            f"Vector space {space.space_key} cannot embed", reason=space.mismatch or "no_provider"
        )
    return space.provider


def ingest_pipeline(
    use_neural: bool, target: ChunkIndexTarget | None, organization_id: int | None
) -> str | None:
    """The ingest pipeline a bulk action must name, or ``None``.

    A rebuild target names its own pipeline: the live one embeds with the live model.
    """
    if not use_neural or not _provider_for(target, organization_id).server_side:
        return None
    if target is not None:
        return target.ingest_pipeline
    return settings.OPENSEARCH_NEURAL_PIPELINE


def attach_vectors(
    documents: list[dict[str, Any]],
    use_neural: bool,
    target: ChunkIndexTarget | None,
    organization_id: int | None,
) -> None:
    """Embed ``documents`` in place when an app provider is active (one provider call).

    Raises:
        EmbeddingProviderError: The provider could not embed the batch.
    """
    if not use_neural or not documents:
        return
    provider = _provider_for(target, organization_id)
    if provider.server_side:
        return
    texts = [str(d.get("embedding_text") or d.get("content") or "") for d in documents]
    for document, vector in zip(documents, provider.embed_documents(texts), strict=True):
        document["embedding"] = vector


def app_index_embedding(
    target: ChunkIndexTarget | None, organization_id: int | None
) -> tuple[bool, str] | None:
    """``(use_neural, provenance)`` under an app provider, or ``None`` under ``opensearch``.

    ``None`` leaves the caller on the pipeline path, whose label is resolved by the pipeline
    check (``"neural"`` = unknown, #437). An app provider stamps its spec's model.
    """
    provider = _provider_for(target, organization_id)
    if provider.server_side:
        return None
    return settings.OPENSEARCH_NEURAL_SEARCH_ENABLED, provider.spec.model
