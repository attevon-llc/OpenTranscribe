"""Speaker-to-speaker match records: the kNN query and the stored pairs."""

import logging
from typing import TYPE_CHECKING
from typing import Any

import numpy as np
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from app.core.constants.speaker_matching import SPEAKER_CONFIDENCE_MEDIUM
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.speaker import Speaker
from app.models.speaker import SpeakerMatch
from app.services.opensearch_service import find_matching_speaker
from app.services.search.availability_field import exclude_unavailable_clause
from app.services.speaker_matching import match_row_queries as rows
from app.services.speakers import speaker_lookup_queries as lookup
from app.utils.cosine_space import raw_cosine_from_opensearch_score

if TYPE_CHECKING:
    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

logger = logging.getLogger(__name__)

#: Both the hit count and the kNN ``k`` of the speaker-to-speaker match query.
MATCH_CANDIDATES = 20


def build_speaker_match_query(
    self: "SpeakerMatchingService",
    embedding: np.ndarray,
    user_id: int,
    exclude_speaker_id: int,
    organization_id: int | None = None,
) -> dict[str, Any]:
    """Build OpenSearch query for finding speaker matches.

    The one builder for the speaker-to-speaker kNN, so the tenant filter is
    written once for every caller.

    Args:
        embedding: Speaker embedding vector
        user_id: User ID
        exclude_speaker_id: Speaker ID to exclude from results
        organization_id: Tenant scope (None = personal) — org term when
            set, else the personal ``must_not exists`` gate.
        self: The service the method is bound to.

    Returns:
        OpenSearch query dictionary
    """
    from app.services.opensearch_service import _speaker_org_filter_clauses

    filters = [
        {"term": {"user_id": user_id}},
        *_speaker_org_filter_clauses(organization_id, user_ids=[user_id]),
        {
            "bool": {
                "must_not": [
                    {"term": {"speaker_id": exclude_speaker_id}},
                    {"exists": {"field": "document_type"}},  # Exclude profile documents
                ]
            }
        },
        exclude_unavailable_clause(),  # a trashed file's voices are never matched (#1101)
    ]

    return {
        "size": MATCH_CANDIDATES,
        "query": {
            "knn": {
                "embedding": {
                    "vector": embedding.tolist(),
                    "k": MATCH_CANDIDATES,
                    "filter": {"bool": {"filter": filters}},
                }
            }
        },
    }


def create_speaker_match_record(
    self: "SpeakerMatchingService", speaker1_id: int, speaker2_id: int, score: float
) -> bool:
    """Create a new speaker match record in the database.

    Args:
        speaker1_id: First speaker ID (smaller)
        speaker2_id: Second speaker ID (larger)
        score: Confidence score
        self: The service the method is bound to.

    Returns:
        True if match was created successfully
    """
    existing_ids = rows.existing_speaker_ids(self.db, [speaker1_id, speaker2_id])
    if speaker1_id not in existing_ids or speaker2_id not in existing_ids:
        logger.debug(
            f"Skipping speaker match - speaker1_id {speaker1_id} exists: "
            f"{speaker1_id in existing_ids}, speaker2_id {speaker2_id} exists: "
            f"{speaker2_id in existing_ids}"
        )
        return False

    try:
        speaker_match = SpeakerMatch(
            speaker1_id=speaker1_id,
            speaker2_id=speaker2_id,
            confidence=score,
        )
        self.db.add(speaker_match)
        self.db.flush()
        return True
    except SQLAlchemyError:
        logger.warning(
            "Failed to create speaker match between %s and %s",
            speaker1_id,
            speaker2_id,
            exc_info=True,
        )
        self.db.rollback()
        return False


def build_match_result(
    self: "SpeakerMatchingService", matched_speaker: Speaker, score: float
) -> dict[str, Any]:
    """Build a match result dictionary from a speaker.

    Args:
        matched_speaker: Speaker object
        score: Confidence score
        self: The service the method is bound to.

    Returns:
        Match result dictionary
    """
    return {
        "speaker_id": matched_speaker.id,
        "speaker_name": matched_speaker.name,
        "display_name": matched_speaker.display_name,
        "speaker_uuid": str(matched_speaker.uuid),
        "media_file_id": matched_speaker.media_file_id,
        "confidence": score,
        "confidence_level": self.get_confidence_level(score),
    }


def process_match_hit(
    self: "SpeakerMatchingService", hit: dict[str, Any], new_speaker_id: int, threshold: float
) -> dict[str, Any] | None:
    """Process a single OpenSearch match hit.

    Args:
        hit: OpenSearch hit dictionary
        new_speaker_id: ID of the new speaker
        threshold: Minimum similarity threshold
        self: The service the method is bound to.

    Returns:
        Match result dictionary or None if processing failed
    """
    score = raw_cosine_from_opensearch_score(hit["_score"])
    if score < threshold:
        return None

    match_speaker_id = hit.get("_source", {}).get("speaker_id")
    if not match_speaker_id:
        return None

    speaker1_id = min(new_speaker_id, match_speaker_id)
    speaker2_id = max(new_speaker_id, match_speaker_id)

    existing_match = lookup.speaker_match_for_pair(self.db, speaker1_id, speaker2_id)

    if existing_match:
        if score > existing_match.confidence:
            existing_match.confidence = score
            existing_match.updated_at = func.now()
        return None

    if not self._create_speaker_match_record(speaker1_id, speaker2_id, score):
        return None

    matched_speaker = lookup.speaker_by_id(self.db, match_speaker_id)
    if matched_speaker:
        return self._build_match_result(matched_speaker, score)
    return None


def perform_opensearch_query(
    self: "SpeakerMatchingService",
    embedding: np.ndarray,
    user_id: int,
    new_speaker_id: int,
    organization_id: int | None = None,
) -> dict[str, Any] | None:
    """Perform OpenSearch query for speaker matches.

    Args:
        embedding: Speaker embedding vector
        user_id: User ID
        new_speaker_id: ID of the speaker to exclude from the hits
        organization_id: Tenant scope (None = personal)
        self: The service the method is bound to.

    Returns:
        OpenSearch response or None if client unavailable
    """
    from app.core.embedding_models import get_speaker_index
    from app.services.opensearch_service import opensearch_client

    query = self._build_speaker_match_query(
        embedding, user_id, new_speaker_id, organization_id=organization_id
    )
    if opensearch_client is None:
        logger.error("OpenSearch client is not available")
        return None
    response: dict[str, Any] = opensearch_client.search(index=get_speaker_index(), body=query)
    return response


def find_and_store_speaker_matches(
    self: "SpeakerMatchingService",
    new_speaker_id: int,
    embedding: np.ndarray,
    user_id: int,
    threshold: float = SPEAKER_CONFIDENCE_MEDIUM,
    organization_id: OrgScope = UNSCOPED,
    diagnostics: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Find all similar speakers and store matches in the database.

    Matching is best-effort for the callers (a speaker is still processed when the
    index is unreachable), so an OpenSearch failure returns ``[]`` rather than
    raising. It is NOT silent: it is logged with the traceback and recorded in
    ``diagnostics["opensearch_failed"]`` so a caller can tell "could not look"
    from "found nothing". Any other exception (a bug, a DB error) propagates.

    Args:
        new_speaker_id: ID of the newly processed speaker
        embedding: Speaker embedding vector
        user_id: User ID
        threshold: Minimum similarity threshold
        organization_id: Optional hint only. The tenant is derived from the new
            speaker's file, which gates both kNN queries so speaker-match records
            never pair voiceprints across tenants; a hint naming a different
            organization can narrow the answer and never widen it.
        diagnostics: Collector for per-stage diagnostics, or ``None``.
        self: The service the method is bound to.

    Returns:
        List of found matches
    """
    matches: list[dict[str, Any]] = []

    allowed, organization_id = self._scope_gate(user_id, organization_id, speaker_id=new_speaker_id)
    if not allowed:
        return matches

    try:
        search_results = find_matching_speaker(
            embedding.tolist(),
            user_id,
            threshold=threshold,
            exclude_speaker_ids=[new_speaker_id],
            organization_id=organization_id,
        )

        if not search_results:
            return matches

        response = self._perform_opensearch_query(
            embedding, user_id, new_speaker_id, organization_id=organization_id
        )
        if response is None:
            return matches

        for hit in response["hits"]["hits"]:
            match_result = self._process_match_hit(hit, new_speaker_id, threshold)
            if match_result:
                matches.append(match_result)

        self.db.flush()

    except OpenSearchException:
        logger.error(
            "OpenSearch failed finding matches for speaker %s; reporting none found",
            new_speaker_id,
            exc_info=True,
        )
        if diagnostics is not None:
            diagnostics["opensearch_failed"] = True

    return matches
