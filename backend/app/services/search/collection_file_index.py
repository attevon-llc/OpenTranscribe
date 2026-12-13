"""Which indexed files still carry a collection's id (the walk for a deleted collection).

``collection_ids`` is denormalised onto every search document of a file (see
``update_file_access_index``). Once the collection row is gone its members went with it
(``ON DELETE CASCADE``), so Postgres can no longer say which files need their ACL fields
rewritten; the search documents still can, because they have not been rewritten yet.

The walk is a ``composite`` aggregation over ``file_id`` resumed with ``after``
(OpenSearch docs: "Composite aggregation", pagination). It is the keyset page of the index,
not a ``from``/``size`` window and not a ``terms`` aggregation with its bucket ceiling.
"""

from __future__ import annotations

from typing import Any

from app.services.search.chunk_index_topology import all_alias


def indexed_file_ids_page(
    client: Any, collection_id: int, *, after_file_id: int | None, size: int
) -> list[int]:
    """Up to ``size`` file ids, ascending, whose documents list ``collection_id``.

    Args:
        client: OpenSearch client.
        collection_id: Id the documents carry in ``collection_ids``.
        after_file_id: Last file id of the previous page, or None for the first page.
        size: Page size.

    Returns:
        The next page; shorter than ``size`` only on the last page.
    """
    composite: dict[str, Any] = {
        "size": size,
        "sources": [{"file_id": {"terms": {"field": "file_id", "order": "asc"}}}],
    }
    if after_file_id is not None:
        composite["after"] = {"file_id": after_file_id}
    response = client.search(
        index=all_alias(),
        body={
            "size": 0,
            "query": {"term": {"collection_ids": collection_id}},
            "aggs": {"files": {"composite": composite}},
        },
    )
    buckets = (response.get("aggregations") or {}).get("files", {}).get("buckets", [])
    return [int(bucket["key"]["file_id"]) for bucket in buckets]
