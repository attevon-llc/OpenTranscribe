"""Lightweight transcript segments endpoint for pagination.

Returns only transcript segments with pagination metadata,
avoiding the 5+ extra queries that the full file detail endpoint runs.
"""

from __future__ import annotations

import logging
from typing import Any
from typing import Literal
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from sqlalchemy.orm import Session

from app.api.service_scopes import MediaReadContext
from app.api.service_scopes import MediaReadUser
from app.db.base import get_db
from app.schemas.transcript import TranscriptSegmentsPage
from app.services.files.file_route_queries import page_transcript_segments
from app.services.speakers.speaker_provenance_view import ProvenanceViewer
from app.services.speakers.speaker_status_service import SpeakerStatusService
from app.services.transcripts.segment_words import with_words

from .crud import get_media_file_by_uuid
from .redaction_gate import _redaction_pending
from .redaction_gate import _resolve_redaction_for_request
from .transcript_view import _build_grouped_segments
from .transcript_view import _format_transcript_segments
from .transcript_view import redact_response_speakers

router = APIRouter()
logger = logging.getLogger(__name__)

# Upper bound on one page. `handleLoadUpTo` in the SPA asks for however many segments
# stand between the loaded tail and a jump target, so an unbounded limit lets a
# jump-to-end on a 50k-segment file request the whole transcript in one call. The SPA
# pages in a loop instead.
MAX_SEGMENT_PAGE_SIZE = 2000


@router.get("/{file_uuid}/segments", response_model=TranscriptSegmentsPage)
def get_file_segments(
    file_uuid: UUID,
    current_user: MediaReadUser,
    ctx: MediaReadContext,
    segment_limit: int = Query(
        500, ge=1, le=MAX_SEGMENT_PAGE_SIZE, description="Number of segments to return"
    ),
    segment_cursor: str | None = Query(
        None, description="Opaque cursor from the previous page's next_segment_cursor"
    ),
    redact: bool = Query(True, description="Apply content redaction (owner/admin may disable)"),
    include: list[Literal["words"]] = Query(
        default=[],
        description="Optional extras per segment; `words` adds [start_s, end_s, char_start, char_end] "
        "per word, the offsets indexing the text as returned",
    ),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Get paginated transcript segments for a file.

    Lightweight endpoint for "load more" transcript pagination. Returns segments, the
    display grouping that references them, and the total count — no tags, collections,
    speakers list, analytics, or other file metadata.

    ``grouped_segments`` is what the SPA renders, so omitting it here meant paginated
    segments were fetched but never displayed (issue #352). Grouping is O(n) over
    already-materialized objects and adds no query, so the endpoint keeps its
    two-query profile.
    """
    db_file = get_media_file_by_uuid(
        db, str(file_uuid), current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )
    file_id = db_file.id
    # organization_id: without it the reader's tenant redaction floor is never consulted
    # (#988's shape), so "load more" pages came back unmasked under an org floor that the
    # first page (GET /files/{uuid}) applied.
    redaction_cfg, reveal_categories = _resolve_redaction_for_request(
        db, db_file, current_user, bypass=ctx.bypass, redact=redact, organization_id=ctx.org_id
    )

    # Withhold the transcript until redaction finishes (when enabled).
    if _redaction_pending(db, redaction_cfg, db_file):
        return {
            "transcript_segments": [],
            "grouped_segments": [],
            "total_segments": 0,
            "redaction_pending": True,
            "redaction_status": str(db_file.redaction_status) if db_file.redaction_status else None,
        }

    # count (+ the rows before the cursor) + the keyset page (vs 8+ in full detail)
    page = page_transcript_segments(db, file_id, segment_limit, segment_cursor)
    transcript_segments = page.rows

    processed_ids: set[int] = set()
    unique_speakers = []
    for segment in transcript_segments:
        if segment.speaker and int(segment.speaker.id) not in processed_ids:
            processed_ids.add(int(segment.speaker.id))
            unique_speakers.append(segment.speaker)

    # Redact FIRST, then add the computed status (resolved_display_name, status_text): both
    # derive from the voiceprint suggestion the redaction withholds while voiceprints are off.
    redact_response_speakers(
        db, unique_speakers, transcript_segments, ProvenanceViewer.from_context(ctx)
    )
    for speaker in unique_speakers:
        SpeakerStatusService.add_computed_status(speaker)

    formatted_segments = _format_transcript_segments(
        transcript_segments, unique_speakers, redaction_cfg, reveal_categories
    )

    if "words" in include:
        formatted_segments = with_words(transcript_segments, formatted_segments, redaction_cfg)

    return {
        "transcript_segments": formatted_segments,
        "grouped_segments": _build_grouped_segments(
            formatted_segments, index_offset=page.start_index
        ),
        "total_segments": page.total,
        "next_segment_cursor": page.next_cursor,
    }
