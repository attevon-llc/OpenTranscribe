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

import datetime
import logging
import math
from collections.abc import Iterator
from typing import Any

from app.services.ingest_artifacts.index_mapping import DOC_TYPES
from app.services.ingest_artifacts.index_mapping import chunk_plane_clause
from app.services.ingest_artifacts.index_mapping import digest_plane_clause
from app.services.ingest_artifacts.index_mapping import summary_plane_clause
from app.services.search.availability_field import AVAILABILITY_FIELD

logger = logging.getLogger(__name__)

_PAGE = 500
_ACCESS_FIELDS = ("accessible_user_ids", "organization_id", AVAILABILITY_FIELD)

#: ``(document count, sorted accessible user ids, organization id, availability)``.
Fingerprint = tuple[int, tuple[int, ...], int | None, str | None]


def _pages(
    client: Any, index: str, filters: list[dict[str, Any]] | None
) -> Iterator[list[dict[str, Any]]]:
    after: dict[str, Any] | None = None
    while True:
        composite: dict[str, Any] = {
            "size": _PAGE,
            "sources": [{"file": {"terms": {"field": "file_uuid"}}}],
        }
        if after is not None:
            composite["after"] = after
        body: dict[str, Any] = {
            "size": 0,
            "aggs": {
                "files": {
                    "composite": composite,
                    "aggs": {
                        "sample": {"top_hits": {"size": 1, "_source": {"includes": _ACCESS_FIELDS}}}
                    },
                }
            },
        }
        if filters:
            body["query"] = {"bool": {"filter": filters}}
        response = client.search(index=index, body=body)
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


def file_fingerprints(
    client: Any, index: str, filters: list[dict[str, Any]] | None = None
) -> dict[str, Fingerprint]:
    """Every file of ``index`` and its fingerprint. ``index`` must be CONCRETE.

    ``filters`` narrows the survey to one tenant's documents (a tenant move compares only the
    files it moves; the index is shared with other tenants).

    Raises:
        OpenSearchException: a page could not be read. A verification never guesses.
    """
    result: dict[str, Fingerprint] = {}
    for page in _pages(client, index, filters):
        for bucket in page:
            result[str(bucket["key"]["file"])] = fingerprint_of(bucket)
    return result


def mismatched_files(live: dict[str, Fingerprint], built: dict[str, Fingerprint]) -> set[str]:
    """Files whose fingerprints differ, or that exist on one side only (pure)."""
    return {uuid for uuid in live.keys() | built.keys() if live.get(uuid) != built.get(uuid)}


#: Documents compared by :func:`vector_mismatches`, split evenly across the doc types.
VECTOR_SAMPLE_SIZE = 200

#: A copied vector must equal the original; the floor allows only float rounding.
MIN_KEPT_VECTOR_COSINE = 0.999999

_PLANE_CLAUSES = (chunk_plane_clause, digest_plane_clause, summary_plane_clause)


def vector_cosine(left: list[float], right: list[float]) -> float:
    """Raw cosine of two stored vectors (not an OpenSearch score, so no space conversion).

    Returns 0.0 for a zero vector or a length mismatch, which the caller reads as "not kept".
    """
    if len(left) != len(right):
        return 0.0
    norm = math.sqrt(sum(x * x for x in left)) * math.sqrt(sum(y * y for y in right))
    if norm == 0.0:
        return 0.0
    return sum(x * y for x, y in zip(left, right, strict=True)) / norm


def _sample_vectors(client: Any, index: str, before: str, per_plane: int) -> dict[str, list[float]]:
    sampled: dict[str, list[float]] = {}
    for plane_clause in _PLANE_CLAUSES:
        response = client.search(
            index=index,
            body={
                "size": per_plane,
                "_source": ["embedding"],
                "query": {
                    "function_score": {
                        "query": {
                            "bool": {
                                "filter": [
                                    plane_clause(),
                                    {"exists": {"field": "embedding"}},
                                    {"range": {"indexed_at": {"lt": before}}},
                                ]
                            }
                        },
                        # A fixed seed makes the sample reproducible within a run.
                        "random_score": {"seed": 1, "field": "_seq_no"},
                        "boost_mode": "replace",
                    }
                },
            },
        )
        for hit in (response.get("hits") or {}).get("hits") or []:
            vector = (hit.get("_source") or {}).get("embedding")
            if vector:
                sampled[str(hit["_id"])] = vector
    return sampled


def vector_mismatches(
    client: Any, live: str, target: str, *, before_epoch: float, size: int = VECTOR_SAMPLE_SIZE
) -> list[str]:
    """Ids of sampled documents whose vector in ``target`` is not the one in ``live``.

    The check that a copy-mode rebuild really kept the vectors (``_reindex`` moves ``_source``;
    this proves the vectors came along). The sample is stratified over the doc types and
    limited to documents indexed before the run started, so a file the catch-up re-embedded
    (new ``indexed_at``) is not held to a bit-for-bit standard.

    Raises:
        OpenSearchException: a read failed.
    """
    before = datetime.datetime.fromtimestamp(before_epoch, datetime.UTC).isoformat()
    sampled = _sample_vectors(client, live, before, math.ceil(size / len(DOC_TYPES)))
    if not sampled:
        logger.warning("Vector verify: %s has no documents to sample", live)
        return []
    ids = sorted(sampled)
    response = client.mget(
        index=target, body={"docs": [{"_id": doc_id, "_source": ["embedding"]} for doc_id in ids]}
    )
    kept: dict[str, list[float]] = {
        str(doc["_id"]): (doc.get("_source") or {}).get("embedding") or []
        for doc in response.get("docs") or []
        if doc.get("found")
    }
    return [
        doc_id
        for doc_id in ids
        if vector_cosine(sampled[doc_id], kept.get(doc_id, [])) < MIN_KEPT_VECTOR_COSINE
    ]
