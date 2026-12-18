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

Every clause is built for ONE tenant space (#978 SM-B, ``space_routing.SpaceHandle``): the query
is embedded by that space's provider, so it is compared only with vectors the same model made,
and it is sent to that space's read alias. A space whose served model failed its check (or that
has no provider) builds no clause at all: the caller answers BM25 only, never with another
space's model.

A provider failure returns ``None`` and counts a fallback; callers then build their BM25-only
body, exactly as when neural search is unavailable. It never raises into a handler.
``tests/unit/tooling/test_semantic_clause_single_builder.py`` fails on an inline clause anywhere else.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any

from app.core.config import settings
from app.services.embeddings import telemetry
from app.services.embeddings.base import EmbeddingProvider
from app.services.embeddings.types import EmbeddingProviderError
from app.services.search.query_syntax import SyntaxQuery
from app.services.search.space_routing import SpaceHandle

logger = logging.getLogger(__name__)

#: Query vectors kept per process, keyed by (provider object, text): a provider belongs to one
#: space and one model, so two tenants never share an entry, chat fan-out legs and pagination
#: embed a query once, and a model switch builds a new provider and so a new key. The entry keeps
#: the provider itself so a recycled ``id`` can never match another provider's vector.
_QUERY_CACHE_SIZE = 2048
_query_cache: OrderedDict[tuple[int, str], tuple[EmbeddingProvider, tuple[float, ...]]] = (
    OrderedDict()
)
_query_cache_lock = threading.Lock()


def semantic_search_enabled() -> bool:
    """Whether the deployment has semantic search switched on at all."""
    return settings.OPENSEARCH_NEURAL_SEARCH_ENABLED


def app_provider_active(space: SpaceHandle) -> bool:
    """True when ``space``'s queries are embedded here rather than inside OpenSearch."""
    return space.provider is not None and not space.server_side


def _cached_vector(provider: EmbeddingProvider, text: str) -> tuple[float, ...]:
    key = (id(provider), text)
    with _query_cache_lock:
        entry = _query_cache.get(key)
        if entry is not None and entry[0] is provider:
            _query_cache.move_to_end(key)
            telemetry.count_query_vector_cache(hit=True)
            return entry[1]
    telemetry.count_query_vector_cache(hit=False)
    vector = tuple(provider.embed_query(text))
    with _query_cache_lock:
        _query_cache[key] = (provider, vector)
        while len(_query_cache) > _QUERY_CACHE_SIZE:
            _query_cache.popitem(last=False)
    return vector


def clear_query_vector_cache() -> None:
    """Forget cached query vectors (tests, and after a model switch)."""
    with _query_cache_lock:
        _query_cache.clear()


def query_vector(text: str, space: SpaceHandle) -> list[float] | None:
    """Embed a query in ``space`` with its provider; ``None`` (and a counted fallback) if not.

    Exceptions are not cached by ``lru_cache``, so the next request retries the provider.
    """
    provider = space.provider
    if provider is None or space.mismatch is not None:
        return None
    if isinstance(text, SyntaxQuery):
        text = text.parsed.semantic_text
    try:
        return list(_cached_vector(provider, text))
    except EmbeddingProviderError as exc:
        logger.warning("Query embedding failed (%s); answering BM25-only", exc.reason)
        telemetry.count_semantic_fallback(exc.reason)
        return None


def _syntax_prefilter(query: str, filters: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The kNN ``filter``: the caller's filters plus what the query's syntax rules out.

    An excluded word or phrase is a ``must_not`` and a lone quoted phrase a ``must`` inside the
    clause, so the nearest-neighbour walk skips those chunks; outside it they would only trim
    the ``k`` neighbours already chosen. A plain query adds nothing.
    """
    clauses: dict[str, Any] = {"filter": filters} if filters else {}
    parsed = query.parsed if isinstance(query, SyntaxQuery) else None
    if parsed is not None:
        if parsed.excluded:
            clauses["must_not"] = [
                {"match_phrase": {"content": item.text}} for item in parsed.excluded
            ]
        if parsed.semantic_phrase:
            clauses["must"] = [{"match_phrase": {"content": parsed.semantic_phrase}}]
    return {"filter": {"bool": clauses}} if clauses else {}


def semantic_clause(
    query: str,
    k: int,
    *,
    space: SpaceHandle,
    model_id: str | None,
    filters: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Build the semantic leg for ``query``, or ``None`` when it cannot be built.

    Args:
        query: The text to match semantically.
        k: Nearest neighbours to retrieve.
        space: The tenant's space; its provider embeds the query.
        model_id: The ML Commons model id; required by the ``opensearch`` provider, ignored
            by app providers.
        filters: Filter clauses every returned chunk must satisfy; pre-filtered inside the
            vector search. Omitted (``None`` or empty) means no restriction, as in
            ``bool.filter``.

    Returns:
        ``{"neural": ...}`` or ``{"knn": ...}``, or ``None`` (the space has no usable provider,
        no model id, or the app provider failed: the caller answers BM25-only).
    """
    if not space.semantic_available:
        telemetry.count_semantic_fallback(space.mismatch or "no_provider")
        return None
    prefilter = _syntax_prefilter(query, filters)
    if space.server_side:
        if not model_id:
            return None
        text = query.parsed.semantic_text if isinstance(query, SyntaxQuery) else query
        spec = {"query_text": text, "model_id": model_id, "k": k, **prefilter}
        return {"neural": {"embedding": spec}}
    vector = query_vector(query, space)
    if vector is None:
        return None
    return {"knn": {"embedding": {"vector": vector, "k": k, **prefilter}}}
