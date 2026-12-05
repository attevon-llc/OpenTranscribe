"""Embedding metrics, through the interface agreed with the metrics lane (#1232, plan 2.8).

``app.core.metrics`` gains ``observe_embedding``, ``count_embedding_error``,
``count_semantic_fallback`` and ``set_parity`` in a parallel change. Until both land together
they are resolved at call time and skipped when absent; once merged, replace the lookup with
direct imports and delete this note.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from app.core import metrics

logger = logging.getLogger(__name__)


def _call(name: str, *args: Any) -> None:
    fn: Callable[..., Any] | None = getattr(metrics, name, None)
    if fn is None:
        return
    try:
        fn(*args)
    except Exception:  # metrics never break the embedding path
        logger.debug("metrics.%s failed", name, exc_info=True)


def observe_embedding(provider: str, kind: str, seconds: float) -> None:
    """Record one provider call's latency (``kind`` = ``document`` | ``query``)."""
    _call("observe_embedding", provider, kind, seconds)


def count_embedding_error(provider: str, reason: str) -> None:
    """Count one failed provider call."""
    _call("count_embedding_error", provider, reason)


def count_semantic_fallback(reason: str) -> None:
    """Count one search answered BM25-only because the provider failed."""
    _call("count_semantic_fallback", reason)


def set_parity(ok: bool, min_cosine: float | None) -> None:
    """Publish the startup parity verdict."""
    _call("set_parity", ok, min_cosine)
