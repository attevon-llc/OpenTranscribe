"""Searching speaker profiles by similarity: kNN against the profile documents.

:func:`calculate_profile_similarity` is the profile kNN read speaker matching acts on. The
averaged voiceprint it searches is maintained by ``profile_embedding_service``.
"""

import logging
from typing import Any

from app.core.config import settings
from app.core.embedding_models import get_speaker_index
from app.services.opensearch_service.client import OPENSEARCH_CALL_ERRORS
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.opensearch_service.profiles import SPEAKER_PROFILE_MATCH_THRESHOLD
from app.services.search.availability_field import exclude_unavailable_clause
from app.utils.cosine_space import raw_cosine_from_opensearch_score

logger = logging.getLogger(__name__)


def _check_opensearch_profile_prerequisites(
    user_id: int, *, strict: bool = False
) -> tuple[Any, Any, bool]:
    """Check prerequisites for OpenSearch profile similarity search.

    Returns:
        Tuple of (opensearch_client, None, should_continue)
    """
    from app.services.opensearch_service import opensearch_client

    if not opensearch_client:
        if strict and settings.OPENSEARCH_ENABLED:
            raise OpenSearchUnavailableError("OpenSearch client unavailable")
        logger.warning("OpenSearch client not initialized")
        return None, None, False

    if not opensearch_client.indices.exists(index=get_speaker_index()):
        logger.info("Speakers index does not exist yet, skipping profile similarity search")
        return None, None, False

    return opensearch_client, None, True


def _check_profiles_exist_in_opensearch(
    opensearch_client: Any,
    index_name: str,
    user_id: int,
    accessible_profile_ids: set[int] | None = None,
) -> bool:
    """Check if any profile documents exist for the user/scope in OpenSearch."""
    from app.services.opensearch_service import _is_index_corruption_error
    from app.services.opensearch_service import request_index_selfheal

    # Build filter based on scope
    user_filter: dict[str, Any]
    if accessible_profile_ids is not None:
        user_filter = {"terms": {"profile_id": list(accessible_profile_ids)}}
    else:
        user_filter = {"term": {"user_id": user_id}}

    profile_check_query = {
        "size": 1,
        "query": {
            "bool": {
                "filter": [
                    {"term": {"document_type": "profile"}},
                    user_filter,
                ]
            }
        },
    }

    try:
        profile_check = opensearch_client.search(index=index_name, body=profile_check_query)
        if profile_check["hits"]["total"]["value"] == 0:
            logger.info(f"No profile documents found for user/scope {user_id}, skipping KNN search")
            return False
    except OPENSEARCH_CALL_ERRORS as e:
        if _is_index_corruption_error(e):
            logger.warning(f"Index corruption during profile check, requesting self-heal: {e}")
            request_index_selfheal(index_name)
        logger.warning(
            f"Profile document check failed: {e}, proceeding with KNN query", exc_info=True
        )

    return True


def _execute_knn_search(
    opensearch_client: Any,
    index_name: str,
    embedding: list[float],
    user_id: int,
    threshold: float,
    accessible_profile_ids: set[int] | None = None,
    organization_id: int | None = None,
    *,
    strict: bool = False,
) -> list[dict]:
    """Execute KNN search and return matches above threshold (``strict``: raise on failure)."""
    from app.services.opensearch_service import _is_index_corruption_error
    from app.services.opensearch_service import _speaker_org_filter_clauses
    from app.services.opensearch_service import request_index_selfheal

    if accessible_profile_ids is not None:
        filters = [
            {"term": {"document_type": "profile"}},
            {"terms": {"profile_id": list(accessible_profile_ids)}},
        ]
    else:
        filters = [
            {"term": {"document_type": "profile"}},
            {"term": {"user_id": user_id}},
        ]
    # Tenant gate on profile docs (org term, else exclude org-stamped).
    filters.extend(_speaker_org_filter_clauses(organization_id))
    # Profile documents carry no file (a no-op today); every kNN body uses the one helper.
    filters.append(exclude_unavailable_clause())

    query = {
        "size": 25,
        "query": {
            "knn": {
                "embedding": {
                    "vector": embedding,
                    "k": 25,
                    "filter": {"bool": {"filter": filters}},
                }
            }
        },
    }

    try:
        response = opensearch_client.search(index=index_name, body=query)
    except OPENSEARCH_CALL_ERRORS as e:
        if _is_index_corruption_error(e):
            logger.warning(f"Index corruption during KNN search, requesting self-heal: {e}")
            request_index_selfheal(index_name)
        logger.error(f"Error in OpenSearch KNN search: {e}")
        if strict:
            raise OpenSearchUnavailableError("profile kNN failed") from e
        return []

    return _extract_matches_from_response(response, threshold)


def _extract_matches_from_response(response: dict, threshold: float) -> list[dict]:
    """Extract and filter matches from OpenSearch response.

    OpenSearch cosinesimil returns ``(1 + cosine) / 2`` (range 0-1).
    We convert back to raw cosine (range -1 to 1) so thresholds like
    0.75 mean real cosine similarity.
    """
    matches = []
    for hit in response["hits"]["hits"]:
        cosine_sim = raw_cosine_from_opensearch_score(hit["_score"])

        if cosine_sim < threshold:
            continue

        source = hit["_source"]
        profile_id = source.get("profile_id")
        profile_uuid = source.get("profile_uuid")
        profile_name = source.get("profile_name")

        if not profile_id or not profile_name:
            continue

        matches.append(
            {
                "profile_id": profile_id,
                "profile_uuid": profile_uuid or str(profile_id),
                "profile_name": profile_name,
                "similarity": cosine_sim,
                "embedding_count": source.get("speaker_count", 1),
                "last_update": source.get("updated_at"),
            }
        )

    return matches


def calculate_profile_similarity(
    embedding: list[float],
    user_id: int,
    threshold: float = SPEAKER_PROFILE_MATCH_THRESHOLD,
    accessible_profile_ids: set[int] | None = None,
    organization_id: int | None = None,
    *,
    strict: bool = False,
) -> list[dict]:
    """Find speaker profiles using OpenSearch native kNN search for optimal performance.

    Completely leverages OpenSearch's HNSW algorithm with cosine similarity
    instead of manual calculations for maximum efficiency.

    Args:
        embedding: The embedding to compare against
        user_id: User ID to filter profiles
        threshold: Minimum similarity threshold
        accessible_profile_ids: Optional set of profile IDs to search within
            (for shared profile scope). If None, filters by user_id.
        organization_id: Active org id (None = personal) — tenant gate.
        strict: Raise instead of returning ``[]`` when the cluster could not
            answer, for callers that act on "no profile matched".

    Returns:
        List of matching profiles with similarity scores

    Raises:
        OpenSearchUnavailableError: ``strict`` and the search failed.
    """
    try:
        opensearch_client, _, should_continue = _check_opensearch_profile_prerequisites(
            user_id, strict=strict
        )
        if not should_continue:
            return []

        speaker_index = get_speaker_index()
        if not _check_profiles_exist_in_opensearch(
            opensearch_client,
            speaker_index,
            user_id,
            accessible_profile_ids=accessible_profile_ids,
        ):
            return []

        matches = _execute_knn_search(
            opensearch_client,
            speaker_index,
            embedding,
            user_id,
            threshold,
            accessible_profile_ids=accessible_profile_ids,
            organization_id=organization_id,
            strict=strict,
        )

        logger.info(f"OpenSearch found {len(matches)} profile matches above threshold {threshold}")
        return matches

    except (*OPENSEARCH_CALL_ERRORS, ValueError, KeyError, TypeError) as e:
        logger.error(f"Error in OpenSearch profile similarity search: {e}")
        if strict:
            if isinstance(e, OpenSearchUnavailableError):
                raise
            raise OpenSearchUnavailableError("profile similarity search failed") from e
        return []
