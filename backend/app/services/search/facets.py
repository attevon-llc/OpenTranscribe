"""Query-scoped facets: counts of FILES for the current query, per facet (#1076 SQ-F).

One ``size: 0`` request, never ``aggs`` on the collapsed hybrid body (that raises the
``ArrayIndexOutOfBoundsException`` documented in ``collapse_bodies.py``). Counts are over the
keyword (BM25) matches of the query, inside the SAME scope the results use: the body's filter
is built by :func:`filters._build_filters` (ACL clause with the availability stamp, tenant gate,
chunk plane, hidden files), so a facet can never count a file the caller cannot see. An empty
query counts every visible file. kNN has no total, so semantic-only matches are not counted.

Unit is files: every bucket carries a ``cardinality`` on ``file_uuid`` (doc counts are chunk
counts and would grow with file length). Multi-select: each facet's aggregation is wrapped in a
``filter`` aggregation holding every OTHER facet's selection, and the hit query holds none
(https://docs.opensearch.org/latest/aggregations/bucket/filter/).
Aggregations are bounded: ``terms`` carry an explicit ``size``, the histogram is monthly.
The request goes with ``request_cache=SEARCH_REQUEST_CACHE`` (default true; shard request cache,
cached for ``size: 0``;
https://docs.opensearch.org/latest/search-plugins/caching/request-cache/): the key is the whole
body, which carries the caller's ACL terms, so a cached answer is never shared across callers.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.constants.files import FILE_TYPE_MIME_PREFIXES
from app.core.exceptions import ServiceUnavailableError
from app.services.opensearch_service import client as _client
from app.services.search.filters import _build_filters
from app.services.search.filters import facet_selection_clauses
from app.services.search.query_building import _build_text_query
from app.services.search.search_infra import _chunks_index_verified
from app.services.search.space_routing import resolve

logger = logging.getLogger(__name__)

#: Buckets returned per terms facet; the UI's "show more" works inside this bound.
FACET_BUCKET_LIMIT = 50
#: Exact up to this many distinct files per bucket (as ``collapse_bodies.py`` does).
_FILES_PRECISION = 10000
#: Filters that become facet selections (`filters.facet_selection_clauses`) ...
_SELECTION_KEYS = frozenset(
    {"speakers", "tags", "file_type", "collection_id", "language", "date_from", "date_to"}
)
#: ... and filters that narrow every facet alike.
_SCOPE_KEYS = frozenset(
    {
        "min_duration",
        "max_duration",
        "min_file_size",
        "max_file_size",
        "title_filter",
        "file_uuid",
    }
)
_TEXT_FIELDS = ["content", "content.exact"]
_FILES_AGG = {
    "files": {"cardinality": {"field": "file_uuid", "precision_threshold": _FILES_PRECISION}}
}

#: Facet name -> the selection key whose clauses it must NOT apply to itself.
_TERMS_FACETS: dict[str, tuple[str, str]] = {
    "speakers": ("speakers", "speaker"),
    "tags": ("tags", "tags"),
    "languages": ("language", "language"),
    "collections": ("collection", "collection_ids"),
}


def _terms_agg(field: str) -> dict[str, Any]:
    return {
        "terms": {
            "field": field,
            "size": FACET_BUCKET_LIMIT,
            "order": {"files": "desc"},
        },
        "aggs": _FILES_AGG,
    }


def _facet_aggs() -> dict[str, dict[str, Any]]:
    """Facet name -> its aggregation body (the part inside its ``filter`` wrapper)."""
    aggs = {name: _terms_agg(field) for name, (_, field) in _TERMS_FACETS.items()}
    aggs["file_types"] = {
        "filters": {
            "filters": {
                family: {"prefix": {"content_type": prefix}}
                for family, prefix in FILE_TYPE_MIME_PREFIXES.items()
            }
        },
        "aggs": _FILES_AGG,
    }
    aggs["dates"] = {
        "date_histogram": {
            "field": "upload_time",
            "calendar_interval": "month",
            "min_doc_count": 1,
        },
        "aggs": _FILES_AGG,
    }
    return aggs


#: Facet name -> selection key (the clause a facet leaves out of its own aggregation).
_OWN_SELECTION = {
    **{name: key for name, (key, _) in _TERMS_FACETS.items()},
    "file_types": "file_type",
    "dates": "date",
}


def build_facet_body(
    query: str,
    scope_filters: list[dict[str, Any]],
    selections: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """The ``size: 0`` facet request.

    Args:
        query: The search text; blank counts every visible file.
        scope_filters: ACL, tenant, plane, hidden-file and non-faceted filter clauses
            (``_build_filters`` output), applied to the hit query and so to every facet.
        selections: :func:`filters.facet_selection_clauses` output.
    """
    text = (query or "").strip()
    must = [_build_text_query(text, _TEXT_FIELDS)] if text else []
    aggs: dict[str, Any] = {}
    for name, inner in _facet_aggs().items():
        own = _OWN_SELECTION[name]
        others = [c for key, clauses in selections.items() if key != own for c in clauses]
        aggs[name] = {
            "filter": {"bool": {"filter": others}} if others else {"match_all": {}},
            "aggs": {"buckets": inner},
        }
    return {
        "size": 0,
        "track_total_hits": False,
        "query": {"bool": {"filter": scope_filters, "must": must}},
        "aggs": aggs,
    }


def _bucket_list(agg: dict[str, Any]) -> list[dict[str, Any]]:
    buckets = agg.get("buckets", {}).get("buckets", [])
    if isinstance(buckets, dict):  # `filters` aggregation: keyed buckets
        buckets = [{"key": key, **value} for key, value in buckets.items()]
    return [
        {"key": b.get("key_as_string", b["key"]), "count": int(b["files"]["value"])}
        for b in buckets
        if b.get("files", {}).get("value")
    ]


def get_facets(
    query: str,
    user_id: int,
    organization_id: int | None = None,
    is_admin: bool = False,
    exclude_file_uuids: list[str] | None = None,
    db: Session | None = None,
    **filters: Any,
) -> dict[str, list[dict[str, Any]]]:
    """File counts per facet for ``query``, within the caller's scope and current selections.

    ``db`` is the request's session, for the readable-collection and collection-member
    lookups of the filters; a worker passes none.

    ``filters`` are the keyword filters of ``GET /search``: the faceted ones
    (``_SELECTION_KEYS``) become selections, the rest (``_SCOPE_KEYS``) narrow every facet.
    Anything else is a ``TypeError``.

    Returns:
        ``{"speakers": [{"key", "count"}], "tags", "languages", "collections" (key = integer
        collection id, unresolved), "file_types", "dates"}``; empty lists without an index.

    Raises:
        ServiceUnavailableError: The aggregation request failed (an empty facet list is a
            legitimate answer, an unreachable cluster is not).
    """
    empty: dict[str, list[dict[str, Any]]] = {name: [] for name in _OWN_SELECTION}
    client = _client.opensearch_client
    if not client:
        return empty
    index_name = resolve(organization_id).read_alias
    if not _chunks_index_verified(client, index_name):
        return empty

    unknown = set(filters) - _SELECTION_KEYS - _SCOPE_KEYS
    if unknown:
        raise TypeError(f"get_facets: unknown filter(s) {sorted(unknown)}")
    scope_filters = _build_filters(
        user_id,
        None,
        None,
        None,
        None,
        organization_id=organization_id,
        exclude_file_uuids=exclude_file_uuids,
        include_quarantined=is_admin,
        db=db,
        **{k: v for k, v in filters.items() if k in _SCOPE_KEYS},
    )
    selections = facet_selection_clauses(
        db=db, **{k: v for k, v in filters.items() if k in _SELECTION_KEYS}
    )
    body = build_facet_body(query, scope_filters, selections)
    try:
        response = client.search(
            index=index_name, body=body, request_cache=settings.SEARCH_REQUEST_CACHE
        )
    except Exception as exc:
        logger.error("Error getting facets: %s", exc, exc_info=True)
        raise ServiceUnavailableError("Search facets are temporarily unavailable.") from exc
    aggs = response.get("aggregations", {})
    return {name: _bucket_list(aggs.get(name, {})) for name in _OWN_SELECTION}
