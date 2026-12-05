"""The ONE builder of the transcript plane's semantic (vector) leg (#1232).

``opensearch`` provider: a ``neural`` clause, so OpenSearch embeds the query with its ML
Commons model (needs that model's id). The ``remote`` provider: the query is
embedded here and sent as a plain ``knn`` clause on the same ``embedding`` field, the shape the
speaker plane already uses (``opensearch_service/matching.py``) and
https://docs.opensearch.org/latest/vector-search/ documents.

The caller's filters (access, availability, plane, user filters) are passed INTO the clause as
its ``filter``, so the Lucene engine applies them while it walks the HNSW graph (efficient
k-NN filtering, https://docs.opensearch.org/latest/vector-search/filter-search-knn/efficient-knn-filtering/;
neural query ``filter``, https://docs.opensearch.org/latest/query-dsl/specialized/neural/).
A ``bool.filter`` around the clause alone is a post-filter on the ``k`` nearest chunks of the
WHOLE index, which another tenant's near-duplicates can fill, silently emptying the leg for
the caller (#1076 S2). Callers still wrap the clause in ``bool.must`` beside the same filters.

A provider failure returns ``None`` and counts a fallback; callers then build their BM25-only
body, exactly as when neural search is unavailable. It never raises into a handler.
``tests/unit/test_semantic_clause_single_builder.py`` fails on an inline clause anywhere else.
"""

from __future__ import annotations

import functools
import logging
from typing import Any

from app.core.config import settings
from app.services.embeddings import factory
from app.services.embeddings import telemetry
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.types import EmbeddingProviderError

logger = logging.getLogger(__name__)

#: Query vectors kept per process. Keyed by (model, revision, text), so chat fan-out legs
#: and pagination embed a query once. No invalidation is needed: the key is the full input
#: of a deterministic function, and a model switch changes the key.
_QUERY_CACHE_SIZE = 2048


def get_embedding_provider() -> EmbeddingProvider:
    """The active provider (indirection so tests patch it where it is looked up)."""
    return factory.get_embedding_provider()


def semantic_search_enabled() -> bool:
    """Whether the deployment has semantic search switched on at all."""
    return settings.OPENSEARCH_NEURAL_SEARCH_ENABLED


def app_provider_active() -> bool:
    """True when queries are embedded here rather than inside OpenSearch."""
    return not get_embedding_provider().server_side


@functools.lru_cache(maxsize=_QUERY_CACHE_SIZE)
def _cached_vector(model: str, revision: str | None, text: str) -> tuple[float, ...]:
    del model, revision  # part of the cache key only
    return tuple(get_embedding_provider().embed_query(text))


def clear_query_vector_cache() -> None:
    """Forget cached query vectors (tests, and after a model switch)."""
    _cached_vector.cache_clear()


def query_vector(text: str) -> list[float] | None:
    """Embed a query with the active app provider; ``None`` (and a counted fallback) on failure.

    Exceptions are not cached by ``lru_cache``, so the next request retries the provider.
    """
    spec = get_embedding_provider().spec
    try:
        return list(_cached_vector(spec.model, spec.revision, text))
    except EmbeddingProviderError as exc:
        logger.warning("Query embedding failed (%s); answering BM25-only", exc.reason)
        telemetry.count_semantic_fallback(exc.reason)
        return None


def semantic_clause(
    query: str,
    k: int,
    *,
    model_id: str | None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Build the semantic leg for ``query``, or ``None`` when it cannot be built.

    Args:
        query: The text to match semantically.
        k: Nearest neighbours to retrieve.
        model_id: The ML Commons model id; required by the ``opensearch`` provider, ignored
            by app providers.
        filters: Filter clauses every returned chunk must satisfy; pre-filtered inside the
            vector search. Omitted (``None`` or empty) means no restriction, as in
            ``bool.filter``.

    Returns:
        ``{"neural": ...}`` or ``{"knn": ...}``, or ``None`` (no model id, or the app provider
        failed: the caller answers BM25-only).
    """
    prefilter = {"filter": {"bool": {"filter": filters}}} if filters else {}
    if get_embedding_provider().server_side:
        if not model_id:
            return None
        spec = {"query_text": query, "model_id": model_id, "k": k, **prefilter}
        return {"neural": {"embedding": spec}}
    vector = query_vector(query)
    if vector is None:
        return None
    return {"knn": {"embedding": {"vector": vector, "k": k, **prefilter}}}
