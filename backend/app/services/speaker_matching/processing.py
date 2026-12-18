"""Per-file processing: turn a file's speaker embeddings into matches or stored voiceprints."""

import logging
from typing import TYPE_CHECKING
from typing import Any

import numpy as np

from app.models.speaker import Speaker
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.speakers.smart_speaker_suggestion_service import media_file_org_id

if TYPE_CHECKING:
    from app.services.speaker_matching.speaker_matching_service import SpeakerMatchingService

logger = logging.getLogger(__name__)


def process_speaker_embeddings_native(
    self: "SpeakerMatchingService",
    media_file_id: int,
    user_id: int,
    native_embeddings: dict[int, np.ndarray],
    accessible_profile_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Process pre-computed native speaker embeddings (from PyAnnote centroids).

    Accepts already L2-normalized 256-dim WeSpeaker centroids keyed by
    database speaker ID.  Skips audio-based extraction entirely.

    Args:
        media_file_id: Media file ID.
        user_id: User ID.
        native_embeddings: Mapping of speaker DB ID -> L2-normalized embedding.
        accessible_profile_ids: Optional set of accessible profile IDs for shared matching.
        self: The service the method is bound to.

    Returns:
        List of speaker match results.

    Raises:
        OpenSearchUnavailableError: A match lookup could not answer. The run stops at that
            speaker without recording it and rolls back what is uncommitted: read as "no
            match", the outage would store each voice as a new one.
    """
    # Tenant scope for all stores/queries follows the file's org.
    organization_id = media_file_org_id(self.db, media_file_id)

    # Privacy policy (#1280): the centroids are discarded, never matched or stored.
    if not self._voiceprints_allowed(user_id, organization_id):
        logger.info("Native speaker matching for file %s skipped by privacy policy", media_file_id)
        return []

    results = []
    try:
        for speaker_id, embedding in native_embeddings.items():
            result = self._process_single_speaker(
                speaker_id,
                [embedding],
                user_id,
                media_file_id,
                accessible_profile_ids=accessible_profile_ids,
                organization_id=organization_id,
            )
            if result:
                results.append(result)
    except OpenSearchUnavailableError:
        self.db.rollback()
        self._rename_tracker.discard()
        raise

    self.db.commit()
    self._rename_tracker.flush(self.db)
    return results


def process_single_speaker(
    self: "SpeakerMatchingService",
    speaker_id: int,
    embeddings: list[np.ndarray],
    user_id: int,
    media_file_id: int,
    accessible_profile_ids: set[int] | None = None,
    organization_id: int | None = None,
) -> dict[str, Any] | None:
    """Process a single speaker's embeddings and find matches.

    Args:
        speaker_id: Speaker ID
        embeddings: List of embeddings for this speaker
        user_id: User ID
        media_file_id: Media file ID
        organization_id: Tenant scope (the file's org; None = personal)
        accessible_profile_ids: Profile ids the speaker may be matched against, or ``None``.
        self: The service the method is bound to.

    Returns:
        Speaker processing result or None if failed

    Raises:
        OpenSearchUnavailableError: The match lookup could not answer; nothing is written.
    """
    if not embeddings:
        logger.warning(f"No valid embeddings for speaker {speaker_id}")
        return None

    # A no-match result STORES the voiceprint, so the policy is asked again here rather
    # than trusting that every caller already did.
    if not self._voiceprints_allowed(user_id, organization_id):
        return None

    # Aggregate embeddings for this speaker
    try:
        if len(embeddings) == 1:
            # A single pre-computed centroid, already L2-normalized
            aggregated_embedding = embeddings[0]
        else:
            # Several embeddings: mean + L2-normalize
            stacked = np.stack(embeddings)
            mean_vec = np.mean(stacked, axis=0)
            norm = np.linalg.norm(mean_vec)
            if norm < 1e-8:
                logger.warning(f"Zero mean embedding for speaker {speaker_id}")
                return None
            aggregated_embedding = mean_vec / norm
    except (ValueError, TypeError):
        logger.exception("Error aggregating embeddings for speaker %s", speaker_id)
        return None

    speaker = self.db.query(Speaker).filter(Speaker.id == speaker_id).first()
    if not speaker:
        return None

    # Try to match to known speakers with display names
    match = self.match_speaker_to_known_speakers(
        aggregated_embedding,
        user_id,
        accessible_profile_ids=accessible_profile_ids,
        organization_id=organization_id,
    )

    if match:
        return self._handle_speaker_match(
            speaker,
            match,
            aggregated_embedding,
            user_id,
            media_file_id,
            organization_id=organization_id,
        )
    return self._handle_no_speaker_match(
        speaker,
        aggregated_embedding,
        user_id,
        media_file_id,
        organization_id=organization_id,
    )
