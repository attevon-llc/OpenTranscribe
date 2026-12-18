"""The background half of a speaker merge: voiceprint averaging, cache, search, analytics.

Called by ``tasks.speakers.speaker_merge_task`` after the route has committed the Postgres
side. Lives in ``services`` because a task must not import an endpoint module.
"""

import logging
from typing import Any

from sqlalchemy.orm import Session

from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.speakers.speaker_cleanup import capture_speaker_impact
from app.services.speakers.speaker_cleanup import reconcile_speaker_impact
from app.services.speakers.speakers_profile_workflow import _clear_video_cache_for_speaker

logger = logging.getLogger(__name__)


def _remove_source_voiceprint(source_uuid: str) -> None:
    """Delete a merged-away speaker's voiceprint; say so when it stays (the sweep reconciles it)."""
    from app.services.opensearch_service import remove_speaker_embedding

    if not remove_speaker_embedding(source_uuid):
        logger.warning(f"Merged speaker {source_uuid} voiceprint was not removed from OpenSearch")


def _merge_speaker_embeddings(source_speaker_uuid: str, target: dict[str, Any]) -> None:
    """Merge and average speaker embeddings in OpenSearch.

    Takes the source speaker's UUID rather than the ORM row: this now runs in
    ``process_speaker_merge_background`` (issue #284 A2.6), by which time the source
    Speaker row has already been deleted from Postgres. Only its OpenSearch document
    is still needed, and that is removed later in the same task by
    ``_update_opensearch_speaker_merge`` — so the read here still precedes the delete.

    ``target`` is the surviving speaker as **plain data** (see
    ``speaker_merge_task._load_merge_plan``), not a ``Speaker``. Two OpenSearch reads
    and one write run here; a live ORM instance would lazy-load mid-flight and open a
    transaction underneath them, which is the leak this split exists to remove.
    """
    try:
        import numpy as np

        from app.services.opensearch_service import add_speaker_embedding
        from app.services.opensearch_service import get_speaker_document
        from app.services.opensearch_service import get_speaker_embedding

        source_uuid = str(source_speaker_uuid)
        # The target is read from the index the average is written to, together with the
        # sources it has already averaged in.
        target_doc = get_speaker_document(target["uuid"])
        merged_from = list((target_doc or {}).get("merged_from") or [])
        if source_uuid in merged_from:
            # A replay of a merge lost after its average landed (issue #1159): the stamp
            # was written with the average, so the source is consumed, not averaged again.
            logger.info(f"Speaker {source_uuid} is already averaged into {target['uuid']}")
            _remove_source_voiceprint(source_uuid)
            return

        source_embedding = get_speaker_embedding(source_uuid)
        target_embedding = target_doc["embedding"] if target_doc else None

        if source_embedding and target_embedding:
            # Average the embeddings
            embeddings_array = np.array([source_embedding, target_embedding])
            averaged_embedding = np.mean(embeddings_array, axis=0).tolist()

            # Store the averaged embedding in OpenSearch. The source is stamped in the SAME
            # document write, so the average and the record of it land together.
            add_speaker_embedding(
                speaker_uuid=target["uuid"],
                speaker_id=target["id"],
                user_id=target["user_id"],
                name=target["name"],
                embedding=averaged_embedding,
                profile_id=target["profile_id"],
                media_file_id=target["media_file_id"],
                display_name=target["display_name"],
                segment_count=2,  # Merged from 2 speakers
                # The write replaces the whole document: without the file's tenant an org
                # speaker's voiceprint would come back unstamped, i.e. personal.
                organization_id=target.get("organization_id"),
                merged_from=[*merged_from, source_uuid],
            )
            logger.info(f"Updated target speaker {target['id']} with averaged embedding")
            # Consume the source at once; the stamp above covers a loss before this delete.
            _remove_source_voiceprint(source_uuid)
        else:
            logger.warning("Could not retrieve embeddings for speaker merge")
    except Exception as e:
        logger.exception(f"Error averaging speaker embeddings during merge: {e}")


def _clear_speaker_video_cache(affected_media_files: set[int]) -> None:
    """Clear video cache for affected media files after speaker merge.

    **Takes no caller-owned ``Session``.** One short session per file (via
    ``_clear_video_cache_for_speaker``) rather than one transaction spanning the
    merge task, which previously stayed open across every object delete for both
    sides of the merge.
    """
    for media_file_id in sorted(affected_media_files):
        _clear_video_cache_for_speaker(media_file_id)


def _update_opensearch_speaker_merge(source_speaker_uuid: str, target_speaker_uuid: str) -> None:
    """Update OpenSearch index after speaker merge."""
    try:
        from app.core.embedding_models import get_speaker_index
        from app.services.opensearch_service import client as _os_client
        from app.services.opensearch_service import merge_speaker_embeddings

        # Preserve the target's current collection membership — merge_speaker_embeddings
        # overwrites collection_ids with whatever it's given, and the target's own
        # membership (not the source's, which is being deleted) is what must survive.
        target_collection_ids: list[int] = []
        try:
            if _os_client.opensearch_client is not None:
                existing = _os_client.opensearch_client.get(
                    index=get_speaker_index(), id=str(target_speaker_uuid)
                )
                target_collection_ids = existing.get("_source", {}).get("collection_ids") or []
        except CLUSTER_UNAVAILABLE_ERRORS as lookup_exc:
            logger.warning(
                f"Could not read existing collection_ids for target speaker "
                f"{target_speaker_uuid}, defaulting to empty: {lookup_exc}",
                exc_info=True,
            )

        merge_speaker_embeddings(source_speaker_uuid, target_speaker_uuid, target_collection_ids)
        logger.info(
            f"Merged speaker embeddings in OpenSearch: {source_speaker_uuid} -> {target_speaker_uuid}"
        )
    except Exception as e:
        logger.exception(f"Error merging speaker embeddings in OpenSearch: {e}")


def _refresh_analytics_after_merge(db: Session, affected_media_files: set[int]) -> None:
    """Recalculate analytics for affected media files after speaker merge."""
    try:
        from app.services.files.analytics_service import AnalyticsService

        for media_file_id in affected_media_files:
            if AnalyticsService.refresh_analytics(db, media_file_id):
                logger.info(
                    f"Refreshed analytics for media file {media_file_id} after speaker merge"
                )
            else:
                logger.warning(f"Failed to refresh analytics for media file {media_file_id}")
    except Exception as e:
        logger.exception(f"Error refreshing analytics after speaker merge: {e}")


def _reconcile_speakers_after_merge(
    db: Session, source_speaker_uuid: str, target_speaker_id: int
) -> list[dict[str, Any]]:
    """Finish a merge's aggregates once the target holds the averaged voiceprint.

    The source's own clusters and profile were rebuilt by the endpoint; what is left is
    the TARGET side — its clusters and profile now average a different voiceprint — and
    proof that the source's voiceprint document, deleted by
    ``_update_opensearch_speaker_merge``, is gone. One ``speaker_cleanup`` pass.

    Returns:
        The cleanup's residuals; empty when every aggregate was rebuilt or erased.
    """
    impact = capture_speaker_impact(db, [target_speaker_id], removed=False, reindex=False)
    impact.erase_speaker_uuids.add(source_speaker_uuid)
    return reconcile_speaker_impact(db, impact)
