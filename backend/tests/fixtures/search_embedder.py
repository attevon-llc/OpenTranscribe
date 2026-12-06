"""The embedder the app itself uses for search vectors, for tests that seed their own index.

Since v0.8.0 the engine's ``/v1/embeddings`` embeds both sides of hybrid search
(``SEARCH_EMBEDDING_PROVIDER=remote``): documents get their ``embedding`` written by the app at
index time (``services/search/indexing/vectors.attach_vectors``) and the query is embedded by the
same provider (``semantic_clause``). There is no ML Commons model and no ``text_embedding``
ingest pipeline on a correctly provisioned stack, so a throwaway test index must be seeded the
way production seeds it: embed with ``factory.get_embedding_provider()`` (the provider
``space_routing`` hands the query path for the original family) and write the vector into the
document.

A test that needs the semantic leg and cannot get an embedder FAILS with the reason; it never
skips, because a skip on a correctly provisioned stack hid the whole leg for months.
"""

from __future__ import annotations

from typing import Any

from app.services.embeddings import factory
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.types import EmbeddingProviderError

#: Documents per ``embed_documents`` call; the adapter splits further to the server's own cap.
_SEED_BATCH = 256

#: ``(provider, reason)``: the provider when it can embed, else ``None`` and why not.
EmbedderProbe = tuple[EmbeddingProvider | None, str]


def probe_app_embedder() -> EmbedderProbe:
    """The provider the app embeds search vectors with, proven by one real embedding.

    Returns ``(None, reason)`` when it is server-side (the legacy ``opensearch`` provider, whose
    vectors only an ingest pipeline can make) or the engine does not answer, so keyword-only
    tests of the same module can still run and hybrid tests can fail with the reason.
    """
    provider = factory.get_embedding_provider()
    if provider.server_side:
        return None, (
            "the app embeds search vectors inside OpenSearch (provider 'opensearch'), not through "
            "the engine: SEARCH_EMBEDDING_PROVIDER is not 'remote', or the engine's embeddings have "
            "not been accepted by the parity check (embeddings/parity.py) yet"
        )
    try:
        vectors = provider.embed_documents(["probe"])
    except EmbeddingProviderError as exc:
        return None, (
            f"the embedding server did not embed a probe text ({exc}; reason={exc.reason}); "
            "is the engine up (./opentr.sh status) and serving the search model?"
        )
    if len(vectors) != 1 or len(vectors[0]) != provider.spec.dimension:
        return None, (
            f"the embedding server returned {len(vectors)} vectors of width "
            f"{len(vectors[0]) if vectors else 0} for one probe; the space declares "
            f"{provider.spec.dimension}"
        )
    return provider, ""


def require_embedder(probe: EmbedderProbe) -> EmbeddingProvider:
    """The provider of a probe, or a failure naming why a hybrid test cannot run here."""
    provider, reason = probe
    if provider is None:
        raise AssertionError(f"hybrid search needs the engine's embeddings: {reason}")
    return provider


def embed_in_place(provider: EmbeddingProvider, documents: list[dict[str, Any]]) -> None:
    """Write ``embedding`` into each document from its ``embedding_text``, as ``attach_vectors`` does."""
    for start in range(0, len(documents), _SEED_BATCH):
        batch = documents[start : start + _SEED_BATCH]
        texts = [str(d.get("embedding_text") or d.get("content") or "") for d in batch]
        for document, vector in zip(batch, provider.embed_documents(texts), strict=True):
            document["embedding"] = vector
