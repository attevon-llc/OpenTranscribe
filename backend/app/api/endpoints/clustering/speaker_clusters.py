"""API endpoints for speaker clustering and global speaker management."""

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.masked_media_delivery import OfferKind
from app.api.masked_media_delivery import masked_media_offer
from app.api.masked_media_delivery import masked_stream_response
from app.core.exceptions import DomainError
from app.core.exceptions import StorageError
from app.core.media_origin import has_media
from app.db.base import get_db
from app.db.keyset import InvalidCursorError
from app.engine_client.playback import PlaybackBusyError
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.user import User
from app.schemas.speaker_cluster import BatchVerifyRequest
from app.schemas.speaker_cluster import ClusterPromoteRequest
from app.schemas.speaker_cluster import ClusterSplitRequest
from app.schemas.speaker_cluster import ClusterUnassignRequest
from app.schemas.speaker_cluster import ReclusterRequest
from app.schemas.speaker_cluster import SpeakerClusterUpdate
from app.services.access.permission_service import file_ids_in_scope
from app.services.access.permission_service import org_scope_pred
from app.services.access.request_context import RequestContext
from app.services.clustering.speaker_cluster_queries import cluster_matching
from app.services.clustering.speaker_cluster_queries import count_clusters
from app.services.clustering.speaker_cluster_queries import dissolve_cluster_membership
from app.services.clustering.speaker_cluster_queries import longest_segment_of_speaker
from app.services.clustering.speaker_cluster_queries import speaker_of_user_by_uuid
from app.services.clustering.speaker_cluster_queries import speaker_totals
from app.services.clustering.speaker_clustering_service import SpeakerClusteringService
from app.services.files.file_availability import unavailable_list_exempt
from app.services.playback.delivery import resolve_delivery
from app.services.privacy.redact_view import PrivacyView
from app.services.privacy.redact_view import hide_machine_identities
from app.services.privacy.redact_view import require_voiceprints
from app.services.speakers.speaker_cleanup import SpeakerImpact
from app.services.speakers.speaker_cleanup import raise_if_incomplete
from app.services.speakers.speaker_cleanup import reconcile_speaker_impact
from app.services.voiceprint_upgrade.control import require_no_upgrade
from app.utils.uuid_parse import parse_uuid_or_none

logger = logging.getLogger(__name__)

router = APIRouter()


def _require_uuid(value: str, *, not_found_detail: str) -> None:
    """Reject a malformed UUID path param with the route's 404 detail.

    Cluster/speaker UUIDs arrive as raw ``str`` path params and flow straight into
    ``WHERE uuid = <value>`` against a Postgres ``uuid`` column. A non-UUID string
    makes Postgres raise ``invalid input syntax for type uuid`` mid-query, which
    poisons the transaction and surfaces as an unhandled 500 on the routes that
    have no ``try/except`` (detail, analyze-outliers, unassign, promote, merge,
    split, media-preview). Validating up front turns that into the same 404 these
    routes already return for an unknown UUID — no behavior change for valid input.
    """
    if parse_uuid_or_none(value) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=not_found_detail)


# ---------------------------------------------------------------------------
# Fixed-path routes MUST be defined before wildcard /{cluster_uuid} routes.
# FastAPI matches routes in declaration order, so a wildcard defined first
# would swallow paths like /recluster, /stats, /unverified/inbox, etc.
# ---------------------------------------------------------------------------


@router.get("", response_model=dict[str, Any])
def list_clusters(
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    per_page: int = Query(20, ge=1, le=100),
    search: str | None = Query(None),
    has_label: bool | None = Query(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """List speaker clusters, one keyset page at a time, with filtering."""
    try:
        service = SpeakerClusteringService(db)
        return service.list_clusters(
            user_id=current_user.id,
            cursor=cursor,
            per_page=per_page,
            has_label=has_label,
            search=search,
            organization_id=ctx.org_id,
        )
    except (HTTPException, DomainError, InvalidCursorError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.exception("Error listing clusters: %s", e)
        raise HTTPException(status_code=500, detail="Internal server error") from e


@router.post("/recluster", response_model=dict[str, Any])
def trigger_recluster(
    data: ReclusterRequest | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Trigger full re-clustering of all speakers.

    Answers **409** ``voiceprints_disabled`` (with the layer that turned it off in
    ``locked_by``) when the caller's active scope has voiceprint matching switched off
    (issue #1280). The task itself re-checks every scope it touches at run time and
    leaves a scope that is off exactly as it is. Answers **409**
    ``voiceprint_upgrade_running`` while the voiceprint upgrade runs: ``speakers_v5`` then
    holds only the profiles migrated so far.
    """
    require_voiceprints(db, user_id=current_user.id, organization_id=ctx.org_id)
    require_no_upgrade(db)
    try:
        from app.core import queues
        from app.tasks.clustering import speaker_clustering

        threshold = data.threshold if data and data.threshold is not None else None
        user_id = current_user.id
        # The engine computes the clusters, so the task needs no GPU worker (issue #1083).
        task = speaker_clustering.recluster_all_speakers.apply_async(
            args=[user_id, threshold], queue=queues.CeleryQueues.CPU
        )
        logger.info("Recluster for user %s published", user_id)

        # Send immediate "queued" notification so the UI shows status while
        # the task waits for a worker to pick it up.
        from app.tasks.clustering.speaker_clustering import _send_clustering_progress

        # Logs its own delivery failures and never raises.
        _send_clustering_progress(
            user_id,
            step=0,
            total_steps=0,
            message="Queued...",
            progress=0.0,
            running=True,
        )

        return {
            "status": "started",
            "task_id": task.id,
            "message": "Re-clustering started in background",
        }
    except (HTTPException, DomainError):
        # Re-raise deliberate HTTP responses unchanged. The broad handler below turns
        # anything it catches into a 500, which would report a deliberate 401/403/404/422
        # raised inside this block as an internal server error (issue #431).
        raise
    except Exception as e:
        logger.exception("Error triggering recluster: %s", e)
        raise HTTPException(status_code=500, detail="Failed to start re-clustering") from e


@router.get("/unverified/inbox", response_model=dict[str, Any])
def get_unverified_inbox(
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    per_page: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """One keyset page of the unverified speakers for the inbox."""
    service = SpeakerClusteringService(db)
    return service.get_unverified_speakers(
        user_id=current_user.id,
        cursor=cursor,
        per_page=per_page,
        include_quarantined=unavailable_list_exempt(ctx.bypass),
        organization_id=ctx.org_id,
    )


@router.post("/batch-verify", response_model=dict[str, Any])
def batch_verify(
    data: BatchVerifyRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Batch verify multiple speakers.

    A speaker the user unassigned from (or rejected) the identity being applied is
    skipped and listed in ``blocked_speaker_uuids`` (issue #1233). ``override_unassignment``
    lifts that correction, for exactly one speaker; with more it is a 422.
    """
    service = SpeakerClusteringService(db)
    try:
        return service.batch_verify_speakers(
            speaker_uuids=[str(u) for u in data.speaker_uuids],
            user_id=current_user.id,
            action=data.action,
            profile_uuid=str(data.profile_uuid) if data.profile_uuid else None,
            display_name=data.display_name,
            organization_id=ctx.org_id,
            override_unassignment=data.override_unassignment,
        )
    except ValueError as e:
        raise HTTPException(
            status_code=422,
            detail="An unassignment can only be overridden for one speaker at a time",
        ) from e


@router.get("/speakers/{speaker_uuid}/media-preview")
def get_speaker_media_preview(
    speaker_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Get presigned URL and segment timestamps for speaker media preview.

    Returns the source media file URL and the longest transcript segment
    for this speaker so the player can seek directly to their voice.
    """
    _require_uuid(speaker_uuid, not_found_detail="Speaker not found")
    speaker = speaker_of_user_by_uuid(db, speaker_uuid, current_user.id)
    if not speaker:
        raise HTTPException(status_code=404, detail="Speaker not found")

    media_file = speaker.media_file
    if not media_file:
        raise HTTPException(status_code=404, detail="Media file not found")
    # The file must be of the active tenant — this route hands out a presigned URL.
    if media_file.organization_id != ctx.org_id:
        raise HTTPException(status_code=404, detail="Speaker not found")

    # A quarantined file is hidden from its own owner, and this route resolves the
    # file through `speaker.media_file` rather than `get_file_by_uuid_with_permission`
    # — the chokepoint that makes a taken-down file 404 everywhere under `files/`. So
    # without this it handed a non-admin a presigned URL to the RAW SOURCE MEDIA of a
    # taken-down recording, valid for MEDIA_URL_EXPIRE_SECONDS (6h), plus the filename
    # and title. Same class as the thumbnail gate (issue #817), worse payload. Mirrors
    # `speakers.get_speaker_cross_media_occurrences`, which already does this.
    # 404 not 403: "it exists but you may not see it" is itself a disclosure.
    from app.services.files.file_availability import is_unavailable_for

    if is_unavailable_for(ctx.bypass, media_file):
        raise HTTPException(status_code=404, detail="Speaker not found")

    from app.core.config import settings

    ttl_seconds = ctx.bypass.presign_ttl(settings.MEDIA_URL_EXPIRE_SECONDS)
    media_url: str | None = None
    content_type = media_file.content_type or "audio/unknown"
    delivery_kind: str | None = None
    playback: str | None = None
    redaction = "none"
    # A reader whose policy masks audio previews the masked copy: the preview is a seek into the
    # same recording, so the original's audio must not leave through it either. While the copy
    # renders there is no preview, rather than the original. The mask is decided BEFORE
    # playback delivery, so no playback route (original, HLS session) can bypass it.
    offer = masked_media_offer(
        db,
        media_file,
        current_user,
        organization_id=ctx.org_id,
        under_grant=ctx.bypass.under_grant,
        admin_reveal_allowed=ctx.bypass.admin_reveal_allowed,
        reveal_requested=False,
        for_download=False,
    )
    if offer.kind is not OfferKind.ORIGINAL:
        masked = masked_stream_response(offer, media_file, ttl_seconds)
        if isinstance(masked, dict):
            media_url, content_type, redaction = masked["url"], masked["content_type"], "redacted"
            delivery_kind, playback = masked["delivery"], masked["playback"]
        else:
            redaction = "preparing"
    elif media_file.storage_path and has_media(media_file.source_kind):
        # The original's presigned URL, or an HLS playlist URL when no browser plays the
        # original (shared media-streaming TTL; the same decision as /stream-url).
        try:
            delivery = resolve_delivery(
                db, media_file, viewer_id=int(current_user.id), ttl_seconds=ttl_seconds
            )
            media_url, delivery_kind, playback = delivery.url, delivery.delivery, delivery.playback
            content_type = delivery.content_type or content_type
        except (StorageError, PlaybackBusyError):
            logger.exception("Failed to resolve playback for file %s", media_file.id)

    best_seg = longest_segment_of_speaker(db, speaker.id)
    seg_start = float(best_seg.start_time) if best_seg else 0.0
    seg_end = float(best_seg.end_time) if best_seg else 0.0

    # A name a voiceprint made is not offered while this file's voiceprints are off (#1280).
    hide_machine_identities(PrivacyView(db), [speaker])
    speaker_name = speaker.display_name or speaker.name

    return {
        "speaker_uuid": str(speaker.uuid),
        "speaker_name": speaker_name,
        "file_uuid": str(media_file.uuid),
        "file_name": media_file.filename,
        # Display title (matches search results); falls back to the raw filename.
        "title": media_file.title or media_file.filename,
        "content_type": content_type,
        # "none" (the original), "redacted" (the audio-masked copy) or "preparing" (no preview yet).
        "audio_redaction": redaction,
        "start_time": seg_start,
        "end_time": seg_end,
        "media_url": media_url,
        "delivery": delivery_kind,
        "playback": playback,
    }


@router.get("/stats")
def get_clustering_stats(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Get aggregate speaker clustering statistics for the active tenant.

    While voiceprint matching is off for the caller's active scope the clusters are hidden
    (issue #1280), so no speaker counts as clustered and there are no clusters to count.
    """
    user_id = current_user.id
    speaker_filters = [
        Speaker.user_id == user_id,
        Speaker.media_file_id.in_(file_ids_in_scope(ctx.org_id)),
    ]
    total_speakers, clustered = speaker_totals(db, speaker_filters)
    total_clusters = count_clusters(
        db,
        [
            SpeakerCluster.user_id == user_id,
            org_scope_pred(SpeakerCluster.organization_id, ctx.org_id),
        ],
    )

    if not PrivacyView(db).voiceprints_for_scope(user_id, ctx.org_id).enabled:
        clustered = 0
        total_clusters = 0

    return {
        "total_speakers": total_speakers,
        "clustered_speakers": clustered,
        "total_clusters": total_clusters,
        "coverage_pct": round(clustered / total_speakers * 100, 1) if total_speakers else 0,
    }


@router.post("/{cluster_uuid}/analyze-outliers")
def analyze_outliers(
    cluster_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Analyze minority-gender speakers for potential outliers.

    Answers **409** ``voiceprints_disabled`` while the caller's scope has voiceprint
    matching switched off (issue #1280): it compares the members' voiceprints.
    """
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    require_voiceprints(db, user_id=current_user.id, organization_id=ctx.org_id)
    service = SpeakerClusteringService(db)
    try:
        return service.analyze_gender_outliers(
            cluster_uuid, current_user.id, organization_id=ctx.org_id
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.post("/{cluster_uuid}/unassign")
def unassign_speakers(
    cluster_uuid: str,
    request: ClusterUnassignRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Unassign speakers from a cluster with optional blacklisting."""
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    service = SpeakerClusteringService(db)
    try:
        return service.unassign_speakers(
            cluster_uuid,
            [str(u) for u in request.speaker_uuids],
            current_user.id,
            request.blacklist,
            organization_id=ctx.org_id,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


# ---------------------------------------------------------------------------
# Wildcard routes -- these MUST come after all fixed-path routes above.
# ---------------------------------------------------------------------------


@router.get("/{cluster_uuid}", response_model=dict[str, Any])
def get_cluster_detail(
    cluster_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Get cluster detail with all members."""
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    service = SpeakerClusteringService(db)
    result = service.get_cluster_detail(cluster_uuid, current_user.id, organization_id=ctx.org_id)
    if not result:
        raise HTTPException(status_code=404, detail="Cluster not found")
    return result


@router.put("/{cluster_uuid}", response_model=dict[str, Any])
def update_cluster(
    cluster_uuid: str,
    data: SpeakerClusterUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Update cluster label and description."""
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    try:
        cluster = cluster_matching(
            db,
            [
                SpeakerCluster.uuid == cluster_uuid,
                SpeakerCluster.user_id == current_user.id,
                org_scope_pred(SpeakerCluster.organization_id, ctx.org_id),
            ],
        )
        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster not found")

        if data.label is not None:
            cluster.label = data.label if data.label else None
        if data.description is not None:
            cluster.description = data.description

        db.commit()
        db.refresh(cluster)

        return {
            "uuid": str(cluster.uuid),
            "label": cluster.label,
            "description": cluster.description,
            "member_count": int(cluster.member_count or 0),
            "updated_at": cluster.updated_at,
        }

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception("Error updating cluster: %s", e)
        db.rollback()
        raise HTTPException(status_code=500, detail="Internal server error") from e


@router.delete("/{cluster_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_cluster(
    cluster_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> None:
    """Delete a speaker cluster, detaching its members rather than deleting them.

    Consumed by the speaker-cluster management UI when the operator rejects a
    proposed grouping. Any active user, but scoped to their own clusters: the lookup
    filters on ``user_id``, so someone else's cluster is 404.

    Destroys only the grouping. Member speakers survive with ``cluster_id`` reset to
    null, so the transcripts and their labels are untouched and the speakers become
    candidates for re-clustering. The memberships are removed first and the emptied
    cluster is then deleted, row and centroid, by the shared ``speaker_cleanup`` — the
    centroid is an average of the members' voices, so its erasure is verified, and a
    centroid that may survive is reported (503 with a fixed message), not logged at
    debug and forgotten.
    """
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    try:
        cluster = cluster_matching(
            db,
            [
                SpeakerCluster.uuid == cluster_uuid,
                SpeakerCluster.user_id == current_user.id,
                org_scope_pred(SpeakerCluster.organization_id, ctx.org_id),
            ],
        )
        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster not found")

        dissolve_cluster_membership(db, cluster.id)
        db.commit()

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        logger.exception("Error deleting cluster: %s", e)
        db.rollback()
        raise HTTPException(status_code=500, detail="Internal server error") from e

    raise_if_incomplete(
        reconcile_speaker_impact(
            db, SpeakerImpact(owner_ids={int(current_user.id)}, cluster_uuids={cluster_uuid})
        )
    )


@router.post("/{cluster_uuid}/promote", response_model=dict[str, Any])
def promote_cluster(
    cluster_uuid: str,
    data: ClusterPromoteRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Promote a cluster to a speaker profile.

    Answers **409** ``voiceprints_disabled`` while the caller's scope has voiceprint
    matching switched off (issue #1280): the profile is seeded with the cluster's voiceprint.
    """
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    require_voiceprints(db, user_id=current_user.id, organization_id=ctx.org_id)
    service = SpeakerClusteringService(db)
    profile = service.promote_cluster_to_profile(
        cluster_uuid=cluster_uuid,
        name=data.name,
        user_id=current_user.id,
        description=data.description,
        organization_id=ctx.org_id,
    )
    if not profile:
        raise HTTPException(status_code=400, detail="Failed to promote cluster")

    return {
        "profile_uuid": str(profile.uuid),
        "profile_name": profile.name,
        "message": f"Cluster promoted to profile '{profile.name}'",
    }


@router.post("/{source_uuid}/merge/{target_uuid}", response_model=dict[str, Any])
def merge_clusters(
    source_uuid: str,
    target_uuid: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Merge source cluster into target cluster.

    A source member the user unassigned from the target (or its profile, or one of its
    members) is not moved; it stays in the source, which survives with it, and its UUID
    is listed in ``blocked_speaker_uuids`` so the refusal is visible (issue #1233).

    Answers **409** ``voiceprints_disabled`` while the caller's scope has voiceprint
    matching switched off (issue #1280): the merged centroid is a recomputed voiceprint.
    """
    _require_uuid(source_uuid, not_found_detail="Cluster not found")
    _require_uuid(target_uuid, not_found_detail="Cluster not found")
    # Compare parsed values: upper case, bare hex and braces name the same row.
    if parse_uuid_or_none(source_uuid) == parse_uuid_or_none(target_uuid):
        raise HTTPException(status_code=400, detail="Cannot merge cluster with itself")
    require_voiceprints(db, user_id=current_user.id, organization_id=ctx.org_id)
    service = SpeakerClusteringService(db)
    result = service.merge_clusters(
        source_uuid, target_uuid, current_user.id, organization_id=ctx.org_id
    )
    if not result:
        raise HTTPException(status_code=400, detail="Failed to merge clusters")

    return {
        "uuid": str(result.uuid),
        "member_count": int(result.member_count or 0),
        "blocked_speaker_uuids": list(service.blocked_speaker_uuids),
        "message": "Clusters merged successfully",
    }


@router.post("/{cluster_uuid}/split", response_model=dict[str, Any])
def split_cluster(
    cluster_uuid: str,
    data: ClusterSplitRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, Any]:
    """Split speakers from a cluster into a new cluster.

    Answers **409** ``voiceprints_disabled`` while the caller's scope has voiceprint
    matching switched off (issue #1280): the new cluster gets a computed centroid.
    """
    _require_uuid(cluster_uuid, not_found_detail="Cluster not found")
    require_voiceprints(db, user_id=current_user.id, organization_id=ctx.org_id)
    service = SpeakerClusteringService(db)
    new_cluster = service.split_cluster(
        cluster_uuid=cluster_uuid,
        speaker_uuids=[str(u) for u in data.speaker_uuids],
        user_id=current_user.id,
        organization_id=ctx.org_id,
    )
    if not new_cluster:
        raise HTTPException(status_code=400, detail="Failed to split cluster")

    return {
        "uuid": str(new_cluster.uuid),
        "member_count": int(new_cluster.member_count or 0),
        "message": "Cluster split successfully",
    }
