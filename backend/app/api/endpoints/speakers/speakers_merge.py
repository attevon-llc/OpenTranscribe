"""Speaker merge route and its OpenSearch/embedding/analytics helpers."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from redis.exceptions import RedisError
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.db.base import get_db
from app.models.user import User
from app.schemas.speaker import Speaker as SpeakerSchema
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import require_speaker_access
from app.services.files import file_route_queries
from app.services.privacy.redact_view import redact_speaker_rows
from app.services.speakers import speaker_lookup_queries
from app.services.speakers.speaker_cleanup import capture_speaker_impact
from app.services.speakers.speaker_cleanup import raise_if_incomplete
from app.services.speakers.speaker_cleanup import reconcile_speaker_impact
from app.services.speakers.speaker_identity_rules import carry_blacklist
from app.services.speakers.speaker_provenance_view import attach_speaker_provenance
from app.services.speakers.speaker_status_service import SpeakerStatusService
from app.utils.speaker_identity_source import record_speaker_merge

logger = logging.getLogger(__name__)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/{speaker_uuid}/merge/{target_speaker_uuid}", response_model=SpeakerSchema)
def merge_speakers(
    request: Request,
    speaker_uuid: str,
    target_speaker_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> Any:
    """Merge two speakers into one (target absorbs source).

    Both speakers need editor or better in the active tenant, must belong to the
    same tenant, and must be in the same file or have the same owner — a merge
    moves the source's transcript segments onto the target.

    Postgres is updated synchronously so the response is authoritative, and so are the
    clusters and profile the SOURCE belonged to: it is no longer their member, so
    ``speaker_cleanup`` rebuilds (or deletes, if emptied) them before the response
    (issue #1214). Everything downstream of the target — averaging the two voiceprints
    in OpenSearch, deleting the source document, rebuilding the target's clusters and
    profile, clearing the MinIO video cache and refreshing analytics for both files — is
    handed to ``process_speaker_merge_background`` (issue #284 A2.6).
    """
    from app.tasks.speakers.speaker_merge_task import process_speaker_merge_background

    source_speaker = require_speaker_access(
        db,
        speaker_uuid,
        current_user,
        organization_id=ctx.org_id,
        min_permission="editor",
        forbidden_detail="Requires editor permission",
        bypass=ctx.bypass,
    )
    target_speaker = require_speaker_access(
        db,
        target_speaker_uuid,
        current_user,
        organization_id=ctx.org_id,
        min_permission="editor",
        forbidden_detail="Requires editor permission",
        bypass=ctx.bypass,
    )
    if source_speaker.media_file.organization_id != target_speaker.media_file.organization_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Speaker not found")
    if (
        source_speaker.media_file_id != target_speaker.media_file_id
        and source_speaker.user_id != target_speaker.user_id
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Speakers must be in the same file or have the same owner",
        )
    # A merge rewrites the speaker of every segment the source had: on a held file (either
    # side) that is a change to preserved content, so it is refused (legal-hold freeze).
    from app.api.hold_refusal import refuse_if_frozen

    refuse_if_frozen(
        db,
        {int(source_speaker.media_file_id), int(target_speaker.media_file_id)},
        actor=current_user,
        action="speaker_merge",
        request=request,
    )

    # Store profile IDs for embedding updates
    source_profile_id = int(source_speaker.profile_id) if source_speaker.profile_id else None
    target_profile_id = int(target_speaker.profile_id) if target_speaker.profile_id else None
    source_speaker_id = source_speaker.id

    # Update all transcript segments from source to target
    speaker_lookup_queries.reassign_transcript_segments(db, source_speaker.id, target_speaker.id)

    # Get media file IDs that are affected
    affected_media_files = {int(source_speaker.media_file_id), int(target_speaker.media_file_id)}

    # Capture the source identity before the row disappears
    source_speaker_uuid = str(source_speaker.uuid)
    # The clusters/profile the source belonged to, which the CASCADE is about to forget.
    # Its voiceprint stays until the background task has folded it into the target.
    source_impact = capture_speaker_impact(db, [source_speaker_id], removed=False, reindex=False)
    # The source's voice now lives in the target, so a correction the user made on it
    # (not this profile, not that speaker) must outlive the CASCADE that drops its rows.
    carry_blacklist(db, int(source_speaker_id), int(target_speaker.id))

    record_speaker_merge(target_speaker, user_id=current_user.id, merged=source_speaker)
    # Delete the source speaker
    db.delete(source_speaker)
    db.commit()

    # The source is no longer a member: its clusters and profile drop it NOW, not when the
    # background task gets to it (issue #1214). The target side waits for the averaged
    # voiceprint and is rebuilt by process_speaker_merge_background. A failure is raised
    # only after the rest of the merge has been dispatched.
    source_residual = reconcile_speaker_impact(db, source_impact)
    db.refresh(target_speaker)

    # Hand the OpenSearch / MinIO / analytics work to the background worker
    process_speaker_merge_background.delay(
        source_speaker_uuid=source_speaker_uuid,
        target_speaker_uuid=str(target_speaker.uuid),
        user_id=current_user.id,
        source_speaker_id=source_speaker_id,
        source_profile_id=source_profile_id,
        target_profile_id=target_profile_id,
        media_file_ids=sorted(affected_media_files),
    )
    logger.info(
        f"Queued background merge processing for {source_speaker_uuid} -> {target_speaker.uuid}"
    )

    # `_update_opensearch_speaker_merge` (in the background task above) only
    # touches the speaker/voiceprint index — every segment that used to belong
    # to the source speaker was just reassigned to the target in Postgres, but
    # the chunk plane's `speaker`/`speakers` snapshot and turn grouping for
    # both files kept the pre-merge attribution until a full reindex ran
    # (issue #666). One file when source and target share a recording, two
    # when they don't.
    from app.services.search.reindex_dispatch import dispatch_transcript_reindex

    for media_file_id in affected_media_files:
        merged_file = file_route_queries.get_file_by_id(db, media_file_id)
        if merged_file:
            dispatch_transcript_reindex(
                file_id=merged_file.id,
                file_uuid=str(merged_file.uuid),
                user_id=int(merged_file.user_id),
                db=db,
            )

    # Invalidate caches
    try:
        from app.services.system.redis_cache_service import redis_cache

        redis_cache.invalidate_speakers(current_user.id)
        redis_cache.invalidate_user_files(current_user.id)
    except RedisError as e:
        logger.warning(f"Cache invalidation failed (non-critical): {e}", exc_info=True)

    raise_if_incomplete(source_residual)

    # Add computed status fields
    redact_speaker_rows(db, [target_speaker])
    attach_speaker_provenance(db, [target_speaker], ctx)
    SpeakerStatusService.add_computed_status(target_speaker)

    return target_speaker
