"""Hand one file's loaded metadata to the indexer.

``tasks.reindex_task._extract_file_metadata`` reads a file's segments, speakers, tags and access
into one dict. The full reindex and the chunk-size rebuild both index from it, so the mapping
from that dict to ``reindex_transcript``'s arguments lives here once.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

if TYPE_CHECKING:
    from app.services.search.chunking_settings import ChunkParams
    from app.services.search.indexing_service import TranscriptIndexingService


def reindex_from_metadata(
    service: TranscriptIndexingService,
    metadata: dict[str, Any],
    *,
    file_uuid: str,
    user_id: int,
    chunking: ChunkParams | None = None,
) -> int:
    """Re-chunk and re-index one file from its loaded metadata; the number of chunks indexed."""
    return service.reindex_transcript(
        file_id=metadata["file_id"],
        file_uuid=file_uuid,
        user_id=user_id,
        segments=metadata["segments"],
        title=metadata["title"],
        speakers=metadata["speakers"],
        tags=metadata["tags"],
        upload_time=metadata["upload_time"],
        language=metadata["language"],
        content_type=metadata["content_type"],
        duration=metadata["duration"],
        file_size=metadata["file_size"],
        collection_ids=metadata["collection_ids"],
        accessible_user_ids=metadata.get("accessible_user_ids"),
        organization_id=metadata.get("organization_id"),
        availability=metadata["availability"],
        chunking=chunking,
    )
