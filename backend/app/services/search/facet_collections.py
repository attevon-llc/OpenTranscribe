"""Names for the collection facet: the Postgres half of ``facets.py`` (#1076 SQ-F).

The index carries integer ``collection_ids``; the wire carries public UUIDs and names. A
bucket for a collection the caller may not see is dropped, so a facet never reveals that a
hidden collection exists or how many files it holds. Two queries per request, none per bucket.
"""

from typing import Any

from sqlalchemy.orm import Session

from app.services.media_collections.collection_queries import labels_for_ids
from app.services.media_collections.collection_visibility import visible_collection_ids


def label_collection_buckets(
    db: Session,
    user_id: int,
    organization_id: int | None,
    buckets: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """``[{"key": id, "count": n}]`` -> ``[{"uuid", "name", "count"}]``, visible ones only."""
    if not buckets:
        return []
    visible = visible_collection_ids(db, user_id, organization_id)
    wanted = [int(b["key"]) for b in buckets if int(b["key"]) in visible]
    labels = {row.id: row for row in labels_for_ids(db, wanted)}
    return [
        {
            "uuid": str(labels[int(b["key"])].uuid),
            "name": labels[int(b["key"])].name,
            "count": b["count"],
        }
        for b in buckets
        if int(b["key"]) in labels
    ]
