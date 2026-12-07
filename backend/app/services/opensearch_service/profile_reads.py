"""Reads of stored profile voiceprints by public id (the live identity index's source)."""

import logging
from collections.abc import Iterable

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.core.embedding_models import get_speaker_index
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.client import OpenSearchUnavailableError

logger = logging.getLogger(__name__)

#: One ``mget`` carries at most this many profiles (the plan's 1 000 ids per read).
MGET_BATCH = 1000


def get_profile_embeddings_batch(profile_uuids: Iterable[str]) -> dict[str, list[float]]:
    """Profile vectors for up to :data:`MGET_BATCH` profiles in one ``mget``.

    A multi-get addresses documents by id (``profile_<uuid>``), so there is no query to plan,
    no paging and no query per row; it is also real time, so an upsert just written is seen
    without waiting for a refresh. ``_source`` is limited to the vector.

    Args:
        profile_uuids: Public profile ids, at most :data:`MGET_BATCH`.

    Returns:
        Profile uuid to its stored vector, only for profiles that have a document with one.

    Raises:
        OpenSearchUnavailableError: The cluster could not answer. "Could not look" is never
            the same answer as "no voiceprint": the caller must not treat it as a tombstone.
        ValueError: More than :data:`MGET_BATCH` ids.
    """
    ids = [str(u) for u in profile_uuids]
    if len(ids) > MGET_BATCH:
        raise ValueError(f"at most {MGET_BATCH} profiles per read, got {len(ids)}")
    if not ids:
        return {}
    if not _client.opensearch_client:
        if settings.OPENSEARCH_ENABLED:
            raise OpenSearchUnavailableError("OpenSearch client unavailable")
        return {}
    index = get_speaker_index()
    body = {
        "docs": [{"_index": index, "_id": f"profile_{u}", "_source": ["embedding"]} for u in ids]
    }
    try:
        response = _client.opensearch_client.mget(body=body)
    except OpenSearchException as e:
        logger.exception("Error batch-fetching profile vectors: %s", e)
        raise OpenSearchUnavailableError("profile vector batch fetch failed") from e
    found: dict[str, list[float]] = {}
    for doc in response.get("docs", []):
        embedding = (doc.get("_source") or {}).get("embedding") if doc.get("found") else None
        if embedding is not None:
            found[str(doc["_id"]).removeprefix("profile_")] = list(embedding)
    return found
