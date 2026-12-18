"""Speaker-profile embedding storage and profile kNN matching."""

import datetime
import logging
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings
from app.core.constants.speaker_matching import SPEAKER_CONFIDENCE_MEDIUM
from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5
from app.services.live import voiceprint_events
from app.services.opensearch_service import client as _client
from app.services.opensearch_service import speaker_space
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.opensearch_service.client import _safe_index_exists
from app.services.opensearch_service.indices import ensure_indices_exist
from app.services.opensearch_service.speaker_tenancy import _speaker_org_filter_clauses
from app.services.privacy.policy import assert_profile_embedding_allowed
from app.services.privacy.policy import assert_voiceprint_write_allowed
from app.services.search.availability_field import exclude_unavailable_clause
from app.utils.cosine_space import raw_cosine_from_opensearch_score

logger = logging.getLogger(__name__)


def store_profile_embedding_v4(
    profile_id: int,
    profile_uuid: str,
    profile_name: str,
    embedding: list[float],
    speaker_count: int,
    user_id: int,
    organization_id: int | None = None,
) -> bool:
    """Store consolidated profile embedding in the v4 staging index.

    Same document structure as store_profile_embedding() but targets
    speakers_v4 index for migration pre-population.

    Args:
        profile_id: ID of the speaker profile.
        profile_uuid: UUID of the speaker profile (used as document ID).
        profile_name: Name of the speaker profile.
        embedding: Averaged 256-dim embedding vector.
        speaker_count: Number of speakers contributing to this embedding.
        user_id: ID of the user who owns the profile.
        organization_id: Tenant scope of the file (``None`` for personal scope).

    Returns:
        True if successful, False otherwise.
    """
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return False

    # Tier 3 of the privacy policy: a profile average is a voiceprint (issue #1280), and the
    # profile's own consent and restriction apply too (issue #1132).
    if not assert_voiceprint_write_allowed(user_id, organization_id):
        return False
    if not assert_profile_embedding_allowed(profile_id):
        return False

    v4_index = get_speaker_index_v5()

    try:
        doc = {
            "document_type": "profile",
            "profile_id": profile_id,
            "profile_uuid": str(profile_uuid),
            "profile_name": profile_name,
            "user_id": user_id,
            "embedding": embedding,
            "speaker_count": speaker_count,
            "updated_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        if organization_id is not None:
            doc["organization_id"] = organization_id

        _client.opensearch_client.index(
            index=v4_index,
            body=doc,
            id=f"profile_{profile_uuid}",
            refresh="wait_for",
        )

        logger.info(
            f"Stored v4 profile {profile_uuid} ({profile_name}) embedding "
            f"with {speaker_count} speakers"
        )
        voiceprint_events.publish_profile_upsert(
            str(profile_uuid), user_id=user_id, organization_id=organization_id
        )
        return True

    except OpenSearchException as e:
        logger.exception(f"Error storing v4 profile embedding for {profile_uuid}: {e}")
        return False


# Minimum cosine similarity for an embedding to match a speaker profile.
SPEAKER_PROFILE_MATCH_THRESHOLD = 0.7


def msearch_profile_knn_batch(
    speaker_embeddings: dict[str, list[float]],
    user_id: int,
    threshold: float = SPEAKER_CONFIDENCE_MEDIUM,
    k: int = 10,
    accessible_profile_ids: set[int] | None = None,
    organization_id: int | None = None,
    *,
    strict: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Batch kNN search for profile matches across multiple speakers.

    Executes a single msearch request containing one kNN query per speaker,
    each searching for matching profile documents.

    Args:
        speaker_embeddings: Dict mapping speaker_uuid -> embedding vector.
        user_id: Owner user ID for filtering.
        threshold: Minimum raw cosine similarity to include.
        k: Number of nearest neighbors per query.
        accessible_profile_ids: Optional set of profile IDs to restrict search.
        organization_id: Active org id (None = personal) — tenant gate.
        strict: Raise OpenSearchUnavailableError instead of returning the empty
            answer when the cluster could not answer, so "nothing matched" and
            "could not look" differ.

    Returns:
        Dict mapping speaker_uuid -> list of profile match dicts.

    Raises:
        OpenSearchUnavailableError: ``strict`` and the search failed.
    """
    if not _client.opensearch_client or not speaker_embeddings:
        if strict and speaker_embeddings and settings.OPENSEARCH_ENABLED:
            raise OpenSearchUnavailableError("OpenSearch client unavailable")
        return {uid: [] for uid in speaker_embeddings}

    try:
        ensure_indices_exist()
        speaker_index = get_speaker_index()

        # Build filter (same for all queries)
        if accessible_profile_ids is not None:
            must_filters: list[dict[str, Any]] = [
                {"term": {"document_type": "profile"}},
                {"terms": {"profile_id": list(accessible_profile_ids)}},
            ]
        else:
            must_filters = [
                {"term": {"document_type": "profile"}},
                {"term": {"user_id": user_id}},
            ]
        # Tenant gate on profile documents (org term, else exclude org-stamped).
        must_filters.extend(_speaker_org_filter_clauses(organization_id))
        # Profile documents carry no file, so this is a no-op today; it keeps every kNN body
        # on the one helper (tests/unit/tooling/test_knn_bodies_exclude_unavailable.py).
        must_filters.append(exclude_unavailable_clause())

        # Build msearch body
        msearch_body: list[dict[str, Any]] = []
        uuid_order: list[str] = []

        for speaker_uuid, embedding in speaker_embeddings.items():
            uuid_order.append(speaker_uuid)
            msearch_body.append({"index": speaker_index})
            msearch_body.append(
                {
                    "size": k,
                    "query": {
                        "knn": {
                            "embedding": {
                                "vector": embedding,
                                "k": k,
                                "filter": {"bool": {"must": must_filters}},
                            }
                        }
                    },
                }
            )

        response = _client.opensearch_client.msearch(body=msearch_body)

        results: dict[str, list[dict[str, Any]]] = {}
        for i, speaker_uuid in enumerate(uuid_order):
            matches: list[dict[str, Any]] = []
            resp = response["responses"][i]
            for hit in resp.get("hits", {}).get("hits", []):
                score = raw_cosine_from_opensearch_score(hit["_score"])
                if score >= threshold:
                    source = hit["_source"]
                    matches.append(
                        {
                            "profile_id": source.get("profile_id"),
                            "profile_name": source.get("profile_name"),
                            "speaker_count": source.get("speaker_count"),
                            "similarity": score,
                        }
                    )
            results[speaker_uuid] = matches

        return results

    except OpenSearchException as e:
        logger.exception(f"Error in batch profile kNN search: {e}")
        if strict:
            raise OpenSearchUnavailableError("profile kNN search failed") from e
        return {uid: [] for uid in speaker_embeddings}


def get_profile_embedding(profile_uuid: str, *, strict: bool = False) -> list[float] | None:
    """Get the embedding vector for a speaker profile from OpenSearch.

    Args:
        profile_uuid: UUID of the speaker profile
        strict: Raise instead of returning None when the cluster could not
            answer. Callers that act on "this profile has no centroid"
            (centroid blending) must pass it, or an outage looks like a new profile.

    Returns:
        Embedding vector or None if not found

    Raises:
        OpenSearchUnavailableError: ``strict`` and the lookup failed.
    """
    if not _client.opensearch_client:
        if strict and settings.OPENSEARCH_ENABLED:
            raise OpenSearchUnavailableError("OpenSearch client unavailable")
        logger.warning("OpenSearch client not initialized")
        return None

    try:
        # Ensure indices exist before searching
        ensure_indices_exist()

        # Use UUID-based document ID for profiles
        response = _client.opensearch_client.get(
            index=get_speaker_index(), id=f"profile_{profile_uuid}"
        )

        if response and "_source" in response:
            embedding = response["_source"].get("embedding")
            if embedding is not None:
                return list(embedding)  # Explicit conversion to list[float]
            return None

        return None

    except NotFoundError:
        return None
    except OpenSearchException as e:
        logger.exception(f"Error getting profile embedding: {e}")
        if strict:
            raise OpenSearchUnavailableError("profile embedding lookup failed") from e
        return None


def store_profile_embedding(
    profile_id: int,
    profile_uuid: str,
    profile_name: str,
    embedding: list[float],
    speaker_count: int,
    user_id: int,
    organization_id: int | None = None,
    model_revision: str | None = None,
) -> bool:
    """Store profile embedding with distinct document type for proper filtering.

    Args:
        profile_id: ID of the speaker profile (for internal queries)
        profile_uuid: UUID of the speaker profile (used as document ID)
        profile_name: Name of the speaker profile
        embedding: Embedding vector
        speaker_count: Number of speakers contributing to this embedding
        user_id: ID of the user who owns the profile
        organization_id: Active org id (None = personal). Only written for org
            profiles so personal docs stay org-less (matches the search gate).

        model_revision: The model that produced ``embedding`` when it did not come from
            vectors already in the index; refused when it is not the one ``speakers_v5`` holds.

    Returns:
        True if successful, False otherwise
    """
    if speaker_space.refuses(model_revision, what="a profile vector"):
        return False
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return False

    # Tier 3 of the privacy policy (see store_profile_embedding_v4).
    if not assert_voiceprint_write_allowed(user_id, organization_id):
        return False
    if not assert_profile_embedding_allowed(profile_id):
        return False

    try:
        ensure_indices_exist()

        doc = {
            "document_type": "profile",  # CRITICAL: Distinguish from speakers
            "profile_id": profile_id,
            "profile_uuid": str(profile_uuid),
            "profile_name": profile_name,
            "user_id": user_id,
            "embedding": embedding,
            "speaker_count": speaker_count,
            "updated_at": datetime.datetime.now(datetime.UTC).isoformat(),
        }
        if organization_id is not None:
            doc["organization_id"] = organization_id

        # Use UUID-based prefixed ID to avoid conflicts with speaker documents
        # Use refresh='wait_for' to ensure the update is immediately searchable
        # This prevents race conditions where voice_suggestions show stale profile names
        _client.opensearch_client.index(
            index=get_speaker_index(),
            body=doc,
            id=f"profile_{profile_uuid}",
            refresh="wait_for",
        )

        logger.info(
            f"Stored profile {profile_uuid} ({profile_name}) embedding in OpenSearch with {speaker_count} speakers"
        )
        voiceprint_events.publish_profile_upsert(
            str(profile_uuid), user_id=user_id, organization_id=organization_id
        )
        return True

    except OpenSearchException as e:
        logger.exception(f"Error storing profile embedding: {e}")
        return False


def remove_profile_embedding(profile_uuid: str) -> bool:
    """Remove a profile embedding from all speaker indices (main + v4 staging).

    Profiles are stored with doc ID ``profile_{uuid}`` in both the main index
    and the v4 staging index. Both are cleaned here.

    Args:
        profile_uuid: UUID of the speaker profile

    Returns:
        True when the document is gone from the main index (deleted now, or already absent),
        False when the cluster could not be asked. A caller that must prove erasure treats
        False as a failure; "absent" is the erased state, so a re-run stays idempotent.
    """
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return False

    doc_id = f"profile_{profile_uuid}"
    success = False
    #: The document is gone, or was never there: engines must drop the profile either way.
    gone = True
    try:
        _client.opensearch_client.delete(index=get_speaker_index(), id=doc_id)
        logger.info(f"Removed profile {profile_uuid} embedding from main index")
        success = True
    except NotFoundError:
        logger.debug(f"Profile {profile_uuid} not present in the main speaker index")
        success = True
    except CLUSTER_UNAVAILABLE_ERRORS as e:
        logger.warning(f"Error removing profile {profile_uuid} embedding from main index: {e}")
        gone = False

    # Also clean the v4 staging index. Best-effort by design: the staging index
    # is rebuilt by the migration task, so a stale doc there is self-correcting
    # and must not fail the caller's main-index delete.
    try:
        v4_index = get_speaker_index_v4()
        if _safe_index_exists(v4_index):
            _client.opensearch_client.delete(index=v4_index, id=doc_id)
            logger.debug(f"Removed profile {profile_uuid} from v4 staging index")
    except NotFoundError:
        logger.debug(f"Profile {profile_uuid} not present in the v4 staging index")
    except (OpenSearchUnavailableError, *CLUSTER_UNAVAILABLE_ERRORS) as e:
        logger.warning(f"Could not clean profile {profile_uuid} from the v4 staging index: {e}")

    if gone:
        voiceprint_events.publish_profile_deletes([str(profile_uuid)])
    return success


def find_matching_profiles(
    embedding: list[float],
    user_id: int,
    threshold: float = SPEAKER_PROFILE_MATCH_THRESHOLD,
    size: int = 5,
    organization_id: int | None = None,
    *,
    strict: bool = False,
) -> list[dict[str, Any]]:
    """Find matching speaker profiles using embedding similarity in OpenSearch.

    Args:
        embedding: Query embedding vector
        user_id: User ID to filter results
        threshold: Minimum similarity threshold
        size: Maximum number of results
        organization_id: Active org id (None = personal) — tenant gate.
        strict: Raise OpenSearchUnavailableError instead of returning the empty
            answer when the cluster could not answer, so "nothing matched" and
            "could not look" differ.

    Returns:
        List of matching profiles with similarity scores

    Raises:
        OpenSearchUnavailableError: ``strict`` and the search failed.
    """
    if not _client.opensearch_client:
        if strict and settings.OPENSEARCH_ENABLED:
            raise OpenSearchUnavailableError("OpenSearch client unavailable")
        logger.warning("OpenSearch client not initialized")
        return []

    try:
        # Ensure indices exist before searching
        ensure_indices_exist()

        # KNN search query for profile embeddings
        query = {
            "size": size,
            "query": {
                "knn": {
                    "embedding": {
                        "vector": embedding,
                        "k": size,
                        "filter": {
                            "bool": {
                                "must": [
                                    {"term": {"user_id": user_id}},
                                    {"term": {"document_type": "profile"}},
                                    *_speaker_org_filter_clauses(organization_id),
                                    exclude_unavailable_clause(),
                                ]
                            }
                        },
                    }
                }
            },
            "_source": ["profile_id", "profile_name", "embedding_count", "updated_at"],
        }

        response = _client.opensearch_client.search(index=get_speaker_index(), body=query)

        matches = []
        for hit in response["hits"]["hits"]:
            score = raw_cosine_from_opensearch_score(hit["_score"])
            if score >= threshold:
                source = hit["_source"]
                matches.append(
                    {
                        "profile_id": source["profile_id"],
                        "profile_name": source["profile_name"],
                        "similarity": score,
                        "embedding_count": source["embedding_count"],
                        "last_update": source.get("updated_at"),
                    }
                )

        logger.info(f"Found {len(matches)} profile matches above threshold {threshold}")
        return matches

    except OpenSearchException as e:
        logger.exception(f"Error finding matching profiles: {e}")
        if strict:
            raise OpenSearchUnavailableError("profile search failed") from e
        return []
