"""Repair of the search indices: probe each, repair the unhealthy, rebuild the speaker index.

Ordered so the request transaction is released across the OpenSearch work. ``db`` comes from the
request and lives for the whole request, so the probe round trips used to run with a Postgres
transaction open (ACCESS SHARE held for the length of a possibly-unreachable cluster's
timeouts). The probes and the non-speaker repairs run with nothing held; only
``rebuild_speaker_index`` needs Postgres, and it is left until last so it opens a fresh
transaction of its own.
"""

from __future__ import annotations

import logging
from typing import Any

from opensearchpy import OpenSearch
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v4
from app.core.exceptions import ServiceUnavailableError
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS

logger = logging.getLogger(__name__)


def _probe_index_health(opensearch_client: OpenSearch, indices: list[str]) -> dict[str, str]:
    """Classify each index as ``healthy`` / ``missing`` / ``unhealthy``.

    Two OpenSearch round trips **per index**, so it runs with **no DB session
    held** — hence a plain list in, a plain dict out, and no ``db`` parameter.
    An exception from either probe means "unhealthy": that is the repair trigger,
    and an ``exists`` call that raises is exactly as broken as a failing search.
    The caller has already refused a missing client.
    """
    health: dict[str, str] = {}
    for idx in indices:
        try:
            if not opensearch_client.indices.exists(index=idx):
                health[idx] = "missing"
                continue
            # Test if index is healthy
            opensearch_client.search(index=idx, body={"query": {"match_all": {}}, "size": 0})
            health[idx] = "healthy"
        except CLUSTER_UNAVAILABLE_ERRORS:
            # Per-index isolation: one bad index must not hide the verdict on the others.
            logger.warning("Index health probe failed for %s", idx, exc_info=True)
            health[idx] = "unhealthy"
    return health


def repair_search_indices(db: Session) -> dict[str, Any]:
    """Probe the four search indices and repair the unhealthy ones.

    The speaker index (kNN) is rebuilt from PostgreSQL; the others are closed and reopened or
    force merged. Releases ``db``'s transaction before the OpenSearch phase.

    Returns:
        ``status`` (``success`` or ``partial_failure``), per-index ``indices`` results,
        ``speakers_indexed`` and ``message``.

    Raises:
        ServiceUnavailableError: The OpenSearch client is not available (503).
    """
    from app.services.opensearch_service import _repair_index
    from app.services.opensearch_service import opensearch_client
    from app.services.opensearch_service import rebuild_speaker_index

    if not opensearch_client:
        raise ServiceUnavailableError("OpenSearch client not available")

    speaker_index = get_speaker_index()
    indices = [
        speaker_index,
        settings.OPENSEARCH_TRANSCRIPT_INDEX,
        get_speaker_index_v4(),
        settings.OPENSEARCH_CHUNKS_INDEX,
    ]

    db.close()

    # Phase 1: probe every index, with no Postgres transaction held.
    health = _probe_index_health(opensearch_client, indices)
    results: dict[str, str] = {idx: state for idx, state in health.items() if state != "unhealthy"}
    speakers_indexed = 0

    # Phase 2: repair the non-speaker indices. Still OpenSearch-only.
    for idx in indices:
        if health[idx] != "unhealthy" or idx == speaker_index:
            continue
        results[idx] = "repaired" if _repair_index(idx) else "failed"

    # Phase 3: the one repair that reads Postgres, in a transaction of its own.
    if health.get(speaker_index) == "unhealthy":
        try:
            rebuild_result = rebuild_speaker_index(db)
            if rebuild_result.get("status") == "rebuilt":
                results[speaker_index] = "rebuilt"
                speakers_indexed = rebuild_result.get("speakers_indexed", 0)
            else:
                results[speaker_index] = "failed"
        except Exception as e:
            logger.exception(f"Failed to rebuild speakers index: {e}")
            results[speaker_index] = "failed"

    any_failed = any(v == "failed" for v in results.values())
    return {
        "status": "partial_failure" if any_failed else "success",
        "indices": results,
        "speakers_indexed": speakers_indexed,
        "message": "Some indices could not be repaired."
        if any_failed
        else "Index repair complete.",
    }
