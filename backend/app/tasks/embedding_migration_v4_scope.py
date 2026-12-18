"""Scope and skip logic for the v3->v4 speaker embedding migration.

Migration status, the v4 index clear, the already-migrated file scan and the
privacy-policy (#1280) skip bookkeeping.
"""

import contextlib
import logging
from typing import Any

from opensearchpy.exceptions import OpenSearchException
from sqlalchemy.orm import Session

from app.core.constants.speakers import SPEAKER_SHORT_SEGMENT_MIN_DURATION
from app.core.embedding_models import get_speaker_index_v3
from app.core.embedding_models import get_speaker_index_v3_backup
from app.core.embedding_models import get_speaker_index_v4
from app.db.session_utils import session_or_own
from app.services.embeddings.embedding_mode_service import EmbeddingModeService

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Status helpers (unchanged API)
# ---------------------------------------------------------------------------


def get_migration_status() -> dict:
    """Get the current migration status.

    Degrades gracefully when OpenSearch is unreachable: constructing the client
    never touches the network, so an outage only surfaces on the first real call
    — return the same "not available" envelope as the no-client branch instead
    of letting a connection error bubble up as a 500 from the status endpoint.
    """
    from app.services.opensearch_service import get_opensearch_client

    client = get_opensearch_client()
    if not client:
        return {"status": "error", "message": "OpenSearch not available"}

    current_mode = EmbeddingModeService.detect_mode()
    v3_index = get_speaker_index_v3()
    v4_index = get_speaker_index_v4()
    backup_index = get_speaker_index_v3_backup()
    try:
        v4_exists = client.indices.exists(index=v4_index)
        backup_exists = client.indices.exists(index=backup_index)
    except OpenSearchException as e:
        logger.warning("OpenSearch unreachable while reading migration status: %s", e)
        return {"status": "error", "message": "OpenSearch not available"}

    # Count only speaker documents (exclude profile_ and cluster_ documents
    # which share the same index but have a document_type field)
    speaker_only_query = {"query": {"bool": {"must_not": {"exists": {"field": "document_type"}}}}}

    # Query concrete versioned indices directly (not through alias)
    # A count that cannot be taken is an outage, not zero documents: zero would read as
    # "nothing to migrate" / "migration complete".
    try:
        v3_document_count = (
            client.count(index=v3_index, body=speaker_only_query)["count"]
            if client.indices.exists(index=v3_index)
            else 0
        )
        v4_document_count = (
            client.count(index=v4_index, body=speaker_only_query)["count"] if v4_exists else 0
        )
    except OpenSearchException as e:
        logger.warning("OpenSearch unreachable while counting migration documents: %s", e)
        return {"status": "error", "message": "OpenSearch not available"}

    # If v3 concrete index is empty, check the legacy backup (non-critical)
    if v3_document_count == 0 and backup_exists:
        with contextlib.suppress(Exception):
            v3_document_count = client.count(index=backup_index, body=speaker_only_query)["count"]

    return {
        "current_mode": current_mode,
        "v4_index_exists": v4_exists,
        "v3_document_count": v3_document_count,
        "v4_document_count": v4_document_count,
        "migration_needed": current_mode == "v3",
        "migration_complete": current_mode == "v4" and not backup_exists,
        "transcription_paused": False,
    }


# ---------------------------------------------------------------------------
# Skip-logic helper
# ---------------------------------------------------------------------------


def _count_embeddable_speakers_per_file(
    file_ids: list[int], db: Session | None = None
) -> dict[int, int]:
    """Count speakers that the pipeline will produce embeddings for, per file.

    Any speaker with at least one segment >= SPEAKER_SHORT_SEGMENT_MIN_DURATION
    is counted (the extraction fell back to that lower threshold when a speaker's
    longest merged segment was below SPEAKER_SEGMENT_MIN_DURATION).

    ``db`` is the request's session when an endpoint asks; a task passes none.
    """
    from sqlalchemy import distinct
    from sqlalchemy import func as sa_func

    from app.models.media import TranscriptSegment
    from app.models.speaker import Speaker

    if not file_ids:
        return {}

    with session_or_own(db) as session:
        rows = (
            session.query(Speaker.media_file_id, sa_func.count(distinct(Speaker.id)))
            .join(
                TranscriptSegment,
                (TranscriptSegment.speaker_id == Speaker.id)
                & (TranscriptSegment.media_file_id == Speaker.media_file_id),
            )
            .filter(
                Speaker.media_file_id.in_(file_ids),
                (TranscriptSegment.end_time - TranscriptSegment.start_time)
                >= SPEAKER_SHORT_SEGMENT_MIN_DURATION,
            )
            .group_by(Speaker.media_file_id)
            .all()
        )
        return {int(fid): cnt for fid, cnt in rows}


_ALREADY_MIGRATED_COMPOSITE_PAGE_SIZE = 10000


def _get_already_migrated_file_ids(db: Session | None = None) -> set[int]:
    """Return set of media_file_id values fully migrated in the v4 index.

    Raises:
        OpenSearchException: The index could not be read. An empty set means "nothing
            is migrated" and would make a migration redo every file.
    """
    from app.services.opensearch_service import get_opensearch_client

    client = get_opensearch_client()
    if not client:
        return set()

    v4_index = get_speaker_index_v4()
    if not client.indices.exists(index=v4_index):
        return set()

    try:
        # Issue #657, defect 6: a plain `terms` agg caps at `size` buckets -
        # 50,000 - and silently UNDER-reports past that, which re-processes
        # already-migrated files rather than erroring loudly. `composite`
        # pages through every distinct media_file_id via `after`, with no
        # cap on the total number of buckets visited.
        v4_counts: dict[int, int] = {}
        after: dict[str, Any] | None = None
        page_size = _ALREADY_MIGRATED_COMPOSITE_PAGE_SIZE
        while True:
            composite_agg: dict[str, Any] = {
                "size": page_size,
                "sources": [{"media_file_id": {"terms": {"field": "media_file_id"}}}],
            }
            if after is not None:
                composite_agg["after"] = after
            response = client.search(
                index=v4_index,
                body={
                    "size": 0,
                    "aggs": {"file_ids": {"composite": composite_agg}},
                },
            )
            file_ids_agg = response.get("aggregations", {}).get("file_ids", {})
            buckets = file_ids_agg.get("buckets", [])
            if not buckets:
                break
            for b in buckets:
                v4_counts[int(b["key"]["media_file_id"])] = b["doc_count"]
            after = file_ids_agg.get("after_key")
            if after is None or len(buckets) < page_size:
                break
    except OpenSearchException:
        # Not an empty set: "nothing migrated" would re-migrate every file. The caller
        # decides (the migration task fails; the status probe reports no stalled run).
        logger.error("Could not query v4 index for skip logic", exc_info=True)
        raise

    if not v4_counts:
        return set()

    embeddable_counts = _count_embeddable_speakers_per_file(list(v4_counts.keys()), db)

    fully_migrated: set[int] = set()
    partial_count = 0

    for file_id, v4_count in v4_counts.items():
        embeddable = embeddable_counts.get(file_id, 0)
        if embeddable == 0 or v4_count >= embeddable:
            fully_migrated.add(file_id)
        else:
            partial_count += 1

    if partial_count:
        logger.info(f"Found {partial_count} partially migrated files (will be re-processed)")

    return fully_migrated
