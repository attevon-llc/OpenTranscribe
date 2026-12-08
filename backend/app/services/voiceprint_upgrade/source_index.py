"""The upgrade's OpenSearch reads and deletes on CONCRETE index names (never the alias).

The run reads the legacy index it migrates from by name (``run.source_index``): the ``speakers``
alias already points at ``speakers_v5`` from the first v0.8.0 boot (plan §1.1). Nothing here holds
or takes a database session.

* Speaker documents are the ones with no ``document_type`` (profiles and clusters carry one).
* Existence is checked with ``mget`` and ``_source: false``: a document GET is real-time
  (https://opensearch.org/docs/latest/api-reference/document-apis/get-documents/), so an erasure
  that deleted the document a moment ago is seen without waiting for a refresh, which a search or
  ``_count`` would need.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from opensearchpy.exceptions import NotFoundError

from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v3_backup
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5
from app.core.embedding_models import get_speaker_index_v5_retired

logger = logging.getLogger(__name__)

#: Speaker ids per composite-aggregation page: the same page as ``_get_already_migrated_file_ids``.
SCOPE_PAGE_SIZE = 10_000


class SourceIndexError(RuntimeError):
    """OpenSearch could not answer; the step retries instead of reading it as 'nothing'."""


def client() -> Any:
    """The OpenSearch client, or :class:`SourceIndexError` when none is configured."""
    from app.services.opensearch_service import get_opensearch_client

    os_client = get_opensearch_client()
    if os_client is None:
        raise SourceIndexError("OpenSearch client unavailable")
    return os_client


@dataclass(frozen=True)
class ScopePage:
    """One page of speaker ids found in the source index, and where the next page starts."""

    speaker_ids: list[int]
    after: dict[str, Any] | None


def scope_page(source_index: str, after: dict[str, Any] | None) -> ScopePage:
    """The next ``SCOPE_PAGE_SIZE`` distinct ``speaker_id`` values of the source's speaker documents.

    A ``composite`` aggregation pages through every bucket with ``after``; a ``terms``
    aggregation would silently stop at its ``size`` (#657 defect 6).
    """
    composite: dict[str, Any] = {
        "size": SCOPE_PAGE_SIZE,
        "sources": [{"speaker_id": {"terms": {"field": "speaker_id"}}}],
    }
    if after:
        composite["after"] = after
    body = {
        "size": 0,
        "query": {"bool": {"must_not": [{"exists": {"field": "document_type"}}]}},
        "aggs": {"speakers": {"composite": composite}},
    }
    try:
        response = client().search(index=source_index, body=body)
    except NotFoundError:
        return ScopePage([], None)
    agg = response.get("aggregations", {}).get("speakers", {})
    buckets = agg.get("buckets", [])
    ids = [int(b["key"]["speaker_id"]) for b in buckets if b["key"].get("speaker_id") is not None]
    return ScopePage(ids, agg.get("after_key") if buckets else None)


def existing_ids(index: str, doc_ids: Iterable[str]) -> set[str]:
    """Which of these document ids exist in ``index`` right now (one real-time ``mget``)."""
    ids = sorted({str(i) for i in doc_ids})
    if not ids:
        return set()
    try:
        response = client().mget(index=index, body={"ids": ids}, _source=False)
    except NotFoundError:
        return set()
    return {str(doc["_id"]) for doc in response.get("docs", []) if doc.get("found")}


def delete_v5_speakers(speaker_uuids: Iterable[str]) -> set[str]:
    """Delete these speaker documents from ``speakers_v5``; return the ids still present after.

    One bulk request with ``refresh`` so the check that follows reads the result.
    """
    ids = sorted({str(i) for i in speaker_uuids})
    if not ids:
        return set()
    index = get_speaker_index_v5()
    os_client = client()
    os_client.bulk(body=[{"delete": {"_index": index, "_id": i}} for i in ids], refresh=True)
    return existing_ids(index, ids)


def legacy_indices() -> tuple[str, ...]:
    """Every legacy speaker index the finish step deletes, the retired v5 included."""
    return (
        get_speaker_index_v5_retired(),
        get_speaker_index_v3(),
        get_speaker_index_v4(),
        get_speaker_index_v3_backup(),
    )


def present_legacy_indices() -> list[str]:
    """The legacy indices that exist now (concrete names only)."""
    os_client = client()
    return [name for name in legacy_indices() if os_client.indices.exists(index=name)]


def delete_legacy_indices() -> list[str]:
    """Delete every legacy speaker index; return those that STILL exist afterwards."""
    os_client = client()
    for name in present_legacy_indices():
        try:
            os_client.indices.delete(index=name)
        except NotFoundError:
            continue
        logger.info("Voiceprint upgrade: deleted legacy speaker index %s", name)
    return present_legacy_indices()
