"""Profile the collapsed search request next to its own wall time (#1076 SQ-P, plan 9.2).

``SEARCH_PROFILE`` (off by default) adds ``profile: true`` to the collapsed search body and logs
OpenSearch's shard query and fetch time beside ``took`` and the request's wall-clock time.

The profile is NOT the request time, and reading it as such is the #1064 lesson: the Profile
API times the shard query and fetch phases but not network, queueing or the coordinating
node's work, and a collapsed body's ``inner_hits`` expand phase is not in it at all. On the
keyword body that phase was most of a 0.4-2.0 s request whose profile summed to ~60 ms. So the
log line always carries the wall time, and the gap between the two is the unprofiled part.
A profiled request is never served from the shard request cache.

Docs: https://docs.opensearch.org/latest/api-reference/search-apis/profile/
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)


def profiled(body: dict[str, Any]) -> dict[str, Any]:
    """``body`` with ``profile: true`` when the knob is on, otherwise ``body`` unchanged."""
    return {**body, "profile": True} if settings.SEARCH_PROFILE else body


def log_profile(response: dict[str, Any] | None, wall_ms: float, *, keyword: bool) -> None:
    """Log the profiled shard time, ``took`` and the wall time; nothing without a profile.

    ``keyword`` names the split BM25 execution (#1064), whose first request is the profiled one.
    """
    shards = ((response or {}).get("profile") or {}).get("shards") or []
    if not shards:
        return
    query_ns = fetch_ns = 0
    for shard in shards:
        for search in shard.get("searches", []):
            query_ns += sum(q.get("time_in_nanos", 0) for q in search.get("query", []))
        fetch = shard.get("fetch", [])
        fetch_ns += sum(
            f.get("time_in_nanos", 0) for f in (fetch if isinstance(fetch, list) else [fetch])
        )
    logger.info(
        "SEARCH PROFILE %s: shard query=%.1fms fetch=%.1fms took=%sms wall=%.1fms "
        "(wall - took - profiled = network, queueing and the unprofiled expand phase)",
        "keyword" if keyword else "collapsed",
        query_ns / 1e6,
        fetch_ns / 1e6,
        (response or {}).get("took"),
        wall_ms,
    )
