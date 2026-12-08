"""Speaker embedding removal, merging, and orphan cleanup."""

import datetime
import logging
from typing import Any

from opensearchpy.exceptions import NotFoundError
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.exc import SQLAlchemyError

from app.core.embedding_models import get_speaker_index
from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v3_backup
from app.core.embedding_models import get_speaker_index_v4
from app.core.embedding_models import get_speaker_index_v5
from app.core.embedding_models import get_speaker_index_v5_retired
from app.services.opensearch_service import client as _client
from app.services.opensearch_service.client import CLUSTER_UNAVAILABLE_ERRORS
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.opensearch_service.client import _is_alias
from app.services.opensearch_service.client import _safe_index_exists

logger = logging.getLogger(__name__)


def speaker_embedding_indices() -> list[str]:
    """Every index a speaker/profile embedding can live in, deduplicated, in stable order.

    The alias, ``speakers_v5`` and, while an upgraded install still has them, the legacy v3, v4,
    ``speakers_v3_backup`` and ``speakers_v5_retired`` (a v5 of an older voiceprint recipe). Erasure, purge and residual counts cover all of them: a voiceprint
    left in a legacy index is read by the voiceprint upgrade. Deleting from or counting in an
    absent index is a no-op for every caller, so listing them on a fresh install is safe.
    """
    return list(
        dict.fromkeys(
            (
                get_speaker_index(),
                get_speaker_index_v5(),
                get_speaker_index_v3(),
                get_speaker_index_v4(),
                get_speaker_index_v3_backup(),
                get_speaker_index_v5_retired(),
            )
        )
    )


def merge_speaker_embeddings(
    source_speaker_uuid: str, target_speaker_uuid: str, new_collection_ids: list[int]
) -> dict[str, Any] | None:
    """
    Merge two speaker embeddings (used when combining speakers)

    Args:
        source_speaker_uuid: UUID of speaker to merge from
        target_speaker_uuid: UUID of speaker to merge into
        new_collection_ids: Updated collection IDs for the target
    """
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return None

    try:
        # Delete the source speaker document from main index
        _client.opensearch_client.delete(index=get_speaker_index(), id=str(source_speaker_uuid))

        # Also remove source from v4 staging index if it exists (mid-migration cleanup)
        import contextlib as _ctx

        v4_index = get_speaker_index_v4()
        with _ctx.suppress(Exception):
            if _client.opensearch_client.indices.exists(index=v4_index):
                _client.opensearch_client.delete(index=v4_index, id=str(source_speaker_uuid))

        # Update the target speaker's collections using UUID
        update_body = {
            "doc": {
                "collection_ids": new_collection_ids,
                "updated_at": datetime.datetime.now(datetime.UTC).isoformat(),
            }
        }

        response: dict[str, Any] = _client.opensearch_client.update(
            index=get_speaker_index(),
            id=str(target_speaker_uuid),
            body=update_body,
        )

        logger.info(f"Merged speaker {source_speaker_uuid} into {target_speaker_uuid}")
        return response

    except OpenSearchException as e:
        logger.exception(f"Error merging speaker embeddings: {e}")
        return None


def remove_speaker_embedding(speaker_uuid: str) -> bool:
    """Remove a speaker embedding from all speaker indices (main + v4 staging).

    Cleans both the main speaker index (V3 or post-finalization V4) and the
    v4 staging index if it exists. This prevents orphaned entries when speakers
    are deleted or merged.

    Args:
        speaker_uuid: UUID of the speaker

    Returns:
        True if the main index deletion succeeded, False otherwise
    """
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return False

    success = False

    # Each index is independent: a speaker normally lives in only one of them, so
    # "absent" is the common case and must not stop the loop.
    for idx in speaker_embedding_indices():
        try:
            if _safe_index_exists(idx) or _is_alias(idx):
                _client.opensearch_client.delete(index=idx, id=str(speaker_uuid))
                logger.debug(f"Removed speaker {speaker_uuid} from {idx}")
                success = True
        except NotFoundError:
            logger.debug(f"Speaker {speaker_uuid} not present in {idx}")
        except (OpenSearchUnavailableError, *CLUSTER_UNAVAILABLE_ERRORS) as e:
            # A real failure to delete leaves an orphan voiceprint behind, so it
            # is reported (the periodic consistency task reconciles it) but does
            # not abort cleanup of the remaining indices.
            logger.warning(f"Could not remove speaker {speaker_uuid} from {idx}: {e}")

    if success:
        logger.info(f"Removed speaker {speaker_uuid} from speaker indices")

    return success


def cleanup_orphaned_speaker_embeddings(user_id: int) -> int:
    """
    Remove speaker embeddings from OpenSearch for MediaFiles that no longer exist in PostgreSQL.

    Args:
        user_id: ID of the user to clean up orphaned documents for

    Returns:
        Number of orphaned documents removed
    """
    if not _client.opensearch_client:
        logger.warning("OpenSearch client not initialized")
        return 0

    try:
        from app.db.session_utils import session_scope
        from app.models.media import MediaFile

        with session_scope() as db:
            # Get all existing MediaFile IDs for this user
            existing_media_file_ids = set(
                row[0] for row in db.query(MediaFile.id).filter(MediaFile.user_id == user_id).all()
            )
            logger.info(
                f"Found {len(existing_media_file_ids)} existing MediaFiles for user {user_id}: {existing_media_file_ids}"
            )

        # Query OpenSearch for all speaker documents for this user
        query = {
            "size": 1000,  # Adjust if needed
            "query": {
                "bool": {
                    "must": [
                        {"term": {"user_id": user_id}},
                        {
                            "bool": {"must_not": {"exists": {"field": "document_type"}}}
                        },  # Only speaker docs, not profiles
                    ]
                }
            },
            "_source": ["speaker_id", "speaker_uuid", "media_file_id"],
        }

        response = _client.opensearch_client.search(index=get_speaker_index(), body=query)

        orphaned_speaker_uuids = []
        for hit in response["hits"]["hits"]:
            source = hit["_source"]
            media_file_id = source.get("media_file_id")
            speaker_id = source.get("speaker_id")
            speaker_uuid = source.get("speaker_uuid")

            if media_file_id and media_file_id not in existing_media_file_ids:
                orphaned_speaker_uuids.append(speaker_uuid)
                logger.info(
                    f"Found orphaned speaker {speaker_uuid} (ID: {speaker_id}) referencing non-existent MediaFile {media_file_id}"
                )

        # Delete orphaned documents using UUIDs
        deleted_count = 0
        for speaker_uuid in orphaned_speaker_uuids:
            try:
                _client.opensearch_client.delete(index=get_speaker_index(), id=str(speaker_uuid))
                logger.info(f"Deleted orphaned speaker document for speaker {speaker_uuid}")
                deleted_count += 1
            except OpenSearchException as e:
                logger.exception(f"Error deleting orphaned speaker {speaker_uuid}: {e}")

        logger.info(
            f"Cleanup completed: removed {deleted_count} orphaned speaker documents for user {user_id}"
        )
        return deleted_count

    except (OpenSearchException, SQLAlchemyError) as e:
        # Best-effort maintenance: 0 here means "nothing was removed", and the
        # traceback is the record of why.
        logger.exception(f"Error during orphaned speaker cleanup: {e}")
        return 0
