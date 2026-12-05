"""Embedding metrics: thin wrappers over ``app.core.metrics`` that never break the embedding path."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.core.metrics import count_embedding_error as _count_embedding_error
from app.core.metrics import count_query_vector_cache as _count_query_vector_cache
from app.core.metrics import count_semantic_fallback as _count_semantic_fallback
from app.core.metrics import count_semantic_highlight_skipped as _count_semantic_highlight_skipped
from app.core.metrics import observe_embedding as _observe_embedding
from app.core.metrics import set_parity as _set_parity
from app.core.metrics import set_space_mismatch as _set_space_mismatch

logger = logging.getLogger(__name__)


def _call(name: str, fn: Callable[..., None], *args: Any) -> None:
    try:
        fn(*args)
    except Exception:  # metrics never break the embedding path
        logger.debug("metrics.%s failed", name, exc_info=True)


def observe_embedding(provider: str, kind: str, seconds: float) -> None:
    """Record one provider call's latency (``kind`` = ``document`` | ``query``)."""
    _call("observe_embedding", _observe_embedding, provider, kind, seconds)


def count_embedding_error(provider: str, reason: str) -> None:
    """Count one failed provider call."""
    _call("count_embedding_error", _count_embedding_error, provider, reason)


def count_semantic_fallback(reason: str) -> None:
    """Count one search answered BM25-only because the provider failed."""
    _call("count_semantic_fallback", _count_semantic_fallback, reason)


def count_semantic_highlight_skipped(reason: str) -> None:
    """Count one result page shown without semantic passage marks."""
    _call("count_semantic_highlight_skipped", _count_semantic_highlight_skipped, reason)


def count_query_vector_cache(hit: bool) -> None:
    """Count one query-vector cache lookup; its hit rate is a #1076 SQ-P measurement."""
    _call("count_query_vector_cache", _count_query_vector_cache, hit)


def set_parity(ok: bool, min_cosine: float | None) -> None:
    """Publish the startup parity verdict."""
    _call("set_parity", _set_parity, ok, min_cosine)


def set_space_mismatch(space: str, mismatched: bool) -> None:
    """Publish whether ``space``'s served model disagrees with its index (1 = mismatch)."""
    _call("set_space_mismatch", _set_space_mismatch, space, mismatched)
