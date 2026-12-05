"""Verify a rebuilt chunk index against the live one before the swap (plan section 3.2, step 4).

Per file, the two indices must agree on the document count and on the access tuple
``(accessible_user_ids, organization_id, availability)``. A wrong count is a missing or
orphaned document; a wrong tuple is a permission leak or a resurrected trash item. The whole
corpus is compared (the plan's "stratified sample plus every dirty file" is a subset of that),
paged with a ``composite`` aggregation, which is the documented way to page every bucket of an
aggregation (https://docs.opensearch.org/latest/aggregations/bucket/composite/). Pages are
bounded (``_PAGE``), so memory is linear in the number of files, never in documents.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

from app.services.search.availability_field import AVAILABILITY_FIELD

logger = logging.getLogger(__name__)

_PAGE = 500
_ACCESS_FIELDS = ("accessible_user_ids", "organization_id", AVAILABILITY_FIELD)

#: ``(document count, sorted accessible user ids, organization id, availability)``.
Fingerprint = tuple[int, tuple[int, ...], int | None, str | None]


def _pages(client: Any, index: str) -> Iterator[list[dict[str, Any]]]:
    after: dict[str, Any] | None = None
    while True:
        composite: dict[str, Any] = {
            "size": _PAGE,
            "sources": [{"file": {"terms": {"field": "file_uuid"}}}],
        }
        if after is not None:
            composite["after"] = after
        response = client.search(
            index=index,
            body={
                "size": 0,
                "aggs": {
                    "files": {
                        "composite": composite,
                        "aggs": {
                            "sample": {
                                "top_hits": {"size": 1, "_source": {"includes": _ACCESS_FIELDS}}
                            }
                        },
                    }
                },
            },
        )
        agg = (response.get("aggregations") or {}).get("files") or {}
        buckets = agg.get("buckets") or []
        if not buckets:
            return
        yield buckets
        after = agg.get("after_key")
        if after is None:
            return


def fingerprint_of(bucket: dict[str, Any]) -> Fingerprint:
    """The fingerprint of one composite bucket (pure)."""
    hits = ((bucket.get("sample") or {}).get("hits") or {}).get("hits") or []
    source = (hits[0].get("_source") if hits else None) or {}
    users = source.get("accessible_user_ids") or []
    return (
        int(bucket.get("doc_count") or 0),
        tuple(sorted(int(u) for u in users)),
        source.get("organization_id"),
        source.get(AVAILABILITY_FIELD),
    )


def file_fingerprints(client: Any, index: str) -> dict[str, Fingerprint]:
    """Every file of ``index`` and its fingerprint. ``index`` must be CONCRETE.

    Raises:
        OpenSearchException: a page could not be read. A verification never guesses.
    """
    result: dict[str, Fingerprint] = {}
    for page in _pages(client, index):
        for bucket in page:
            result[str(bucket["key"]["file"])] = fingerprint_of(bucket)
    return result


def mismatched_files(live: dict[str, Fingerprint], built: dict[str, Fingerprint]) -> set[str]:
    """Files whose fingerprints differ, or that exist on one side only (pure)."""
    return {uuid for uuid in live.keys() | built.keys() if live.get(uuid) != built.get(uuid)}
