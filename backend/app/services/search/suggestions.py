"""Autocomplete suggestions and the filter-options facets.

Autocomplete uses the documented ``search_as_you_type`` query
(``multi_match`` ``bool_prefix`` over ``<field>.sayt`` and its shingle subfields,
https://docs.opensearch.org/latest/field-types/supported-field-types/search-as-you-type/), NOT the
completion suggester: that filters only by ``contexts``, and a per-user ACL over shared files
cannot be a context, so it would offer titles of files the caller cannot open.

Both exclude trashed and quarantined files inside the query, through the ACL clause
(``access_filter_clause``) and the ``availability`` field the takedown and trash actions stamp;
``is_admin`` is the quarantine review exemption (``file_availability.unavailable_list_exempt``).
"""

import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.exceptions import ServiceUnavailableError
from app.services.ingest_artifacts.index_mapping import chunk_plane_clause
from app.services.opensearch_service import client as _client
from app.services.search.access_filter import access_filter_clause
from app.services.search.chunk_index_topology import read_alias
from app.services.search.hidden_exclusion import exclude_files_clauses
from app.services.search.search_infra import _chunks_index_verified

logger = logging.getLogger(__name__)


def assistance_scope_filter(
    user_id: int,
    organization_id: int | None,
    *,
    is_admin: bool,
    exclude_file_uuids: list[str] | None,
) -> list[dict[str, Any]]:
    """The filter list every assistance reader (autocomplete, did-you-mean) ANDs into its query.

    Both readers build their own query, so neither inherits ``_build_filters``. A taken-down
    file's speaker names carry no file linkage a post-filter could check (issue #817), so the
    scope is applied inside the query. The chunk-plane clause keeps digest sections out
    (addendum G3).
    """
    from app.services.search.tenant_scope import org_filter_clauses

    return [
        access_filter_clause(user_id, organization_id, include_quarantined=is_admin),
        *org_filter_clauses(organization_id),
        chunk_plane_clause(),
        *exclude_files_clauses(exclude_file_uuids),
    ]


def get_suggestions(
    prefix: str,
    user_id: int,
    limit: int = 8,
    organization_id: int | None = None,
    is_admin: bool = False,
    exclude_file_uuids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Get auto-complete suggestions.

    Args:
        prefix: Search prefix text.
        user_id: Current user ID.
        limit: Maximum number of suggestions.
        organization_id: Active org id (None = personal) — tenant gate.
        is_admin: The quarantine review exemption: quarantined files' titles and
            speakers are suggested. Trashed files' never are.
        exclude_file_uuids: The caller's hidden files (issue #1102), dropped from
            both legs.

    Returns:
        List of suggestion dicts with type, text, and optional metadata.
    """
    if not _client.opensearch_client:
        return []

    index_name = read_alias()

    if not _chunks_index_verified(_client.opensearch_client, index_name):
        return []

    suggestions = []

    scope_filter = assistance_scope_filter(
        user_id, organization_id, is_admin=is_admin, exclude_file_uuids=exclude_file_uuids
    )

    try:
        # Multi-search for title and speaker suggestions
        msearch_body = [
            # Title matches
            {"index": index_name},
            {
                "size": 4,
                "query": {
                    "bool": {
                        "must": [
                            {
                                "multi_match": {
                                    "query": prefix,
                                    "type": "bool_prefix",
                                    "fields": [
                                        "title.sayt",
                                        "title.sayt._2gram",
                                        "title.sayt._3gram",
                                    ],
                                }
                            }
                        ],
                        "filter": scope_filter,
                    }
                },
                "_source": ["title", "file_uuid"],
                "collapse": {"field": "file_uuid"},
            },
            # Speaker matches
            {"index": index_name},
            {
                "size": 0,
                "query": {
                    "bool": {
                        "must": [
                            {
                                "multi_match": {
                                    "query": prefix,
                                    "type": "bool_prefix",
                                    "fields": [
                                        "speaker.sayt",
                                        "speaker.sayt._2gram",
                                        "speaker.sayt._3gram",
                                    ],
                                }
                            }
                        ],
                        "filter": scope_filter,
                    }
                },
                "aggs": {"speakers": {"terms": {"field": "speaker", "size": 4}}},
            },
        ]

        response = _client.opensearch_client.msearch(body=msearch_body)

        # Process title matches
        if len(response.get("responses", [])) > 0:
            title_resp = response["responses"][0]
            for hit in title_resp.get("hits", {}).get("hits", []):
                source = hit["_source"]
                suggestions.append(
                    {
                        "type": "title",
                        "text": source["title"],
                        "file_uuid": source.get("file_uuid"),
                    }
                )

        # Process speaker matches
        if len(response.get("responses", [])) > 1:
            speaker_resp = response["responses"][1]
            buckets = speaker_resp.get("aggregations", {}).get("speakers", {}).get("buckets", [])
            for bucket in buckets:
                suggestions.append(
                    {
                        "type": "speaker",
                        "text": bucket["key"],
                        "count": bucket["doc_count"],
                    }
                )

    except OpenSearchException as e:
        logger.exception(f"Error getting suggestions: {e}")

    return suggestions[:limit]


def get_available_filters(
    user_id: int,
    organization_id: int | None = None,
    is_admin: bool = False,
    exclude_file_uuids: list[str] | None = None,
) -> dict[str, Any]:
    """Return available filter options for the current user.

    Args:
        user_id: Current user ID.
        organization_id: Active org id (None = personal) — tenant gate.
        is_admin: The quarantine review exemption, as on the results page
            (``search.py``'s ``_drop_quarantined_search_hits``). Trashed files are
            never in a facet.
        exclude_file_uuids: The caller's hidden files (issue #1102), left out of
            every facet.

    Returns:
        Dict with speakers, tags, and date_range.

    Raises:
        ServiceUnavailableError: The aggregation query failed.
    """
    if not _client.opensearch_client:
        return {"speakers": [], "tags": [], "date_range": {}}

    index_name = read_alias()

    if not _chunks_index_verified(_client.opensearch_client, index_name):
        return {"speakers": [], "tags": [], "date_range": {}}

    from app.services.search.tenant_scope import org_filter_clauses

    # A facet is an aggregation with no hit list a post-filter could correct, so the takedown
    # and the trash are excluded inside the query (the ACL clause's `availability` term).
    query_filter: list[dict[str, Any]] = [
        access_filter_clause(user_id, organization_id, include_quarantined=is_admin),
        *org_filter_clauses(organization_id),
        # Addendum G3: facet counts are per-document, so
        # digest sections would inflate every speaker and
        # tag bucket by a file-shaped amount.
        chunk_plane_clause(),
        *exclude_files_clauses(exclude_file_uuids),
    ]

    try:
        response = _client.opensearch_client.search(
            index=index_name,
            body={
                "size": 0,
                "query": {"bool": {"filter": query_filter}},
                "aggs": {
                    "speakers": {"terms": {"field": "speaker", "size": 100}},
                    "tags": {"terms": {"field": "tags", "size": 100}},
                    "date_range": {"stats": {"field": "upload_time"}},
                },
            },
        )

        aggs = response.get("aggregations", {})
        speakers = [
            {"name": b["key"], "count": b["doc_count"]}
            for b in aggs.get("speakers", {}).get("buckets", [])
        ]
        tags = [
            {"name": b["key"], "count": b["doc_count"]}
            for b in aggs.get("tags", {}).get("buckets", [])
        ]
        date_stats = aggs.get("date_range", {})

        return {
            "speakers": speakers,
            "tags": tags,
            "date_range": {
                "min": date_stats.get("min_as_string"),
                "max": date_stats.get("max_as_string"),
            },
        }
    except Exception as e:
        # Empty facets are a legitimate answer; an unreachable cluster is not.
        logger.error("Error getting filters: %s", e, exc_info=True)
        raise ServiceUnavailableError("Search filters are temporarily unavailable.") from e
