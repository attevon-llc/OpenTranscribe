"""Read side of clusters: the keyset-paged list, the inbox page and the per-cluster detail."""

import logging
from collections import defaultdict
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import case
from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import contains_eager
from sqlalchemy.orm import joinedload
from sqlalchemy.orm import subqueryload

from app.core.exceptions import StorageError
from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.db.keyset import Keyset
from app.db.keyset import split_page
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.transcript_segment import TranscriptSegment
from app.services.access.permission_service import org_scope_pred
from app.services.clustering.gender import compute_gender_composition
from app.services.files.file_availability import available_pred
from app.services.files.file_availability import exclude_unavailable
from app.services.files.file_availability import is_unavailable
from app.services.privacy.redact_view import redact_speaker_rows
from app.utils.sql_like import escape_like

if TYPE_CHECKING:
    from app.services.clustering.speaker_clustering_service import SpeakerClusteringService

logger = logging.getLogger(__name__)


#: Named or promoted clusters first, then the biggest, the best, the newest; ``id`` makes it
#: total. Each key keeps the NULL placement the list always had (DESC NULLS FIRST unless
#: said otherwise). The list is the caller's own clusters in one tenant (hundreds), read by
#: ``idx_speaker_cluster_user_id`` and sorted in memory: no index can hold the label priority.
_LABEL_PRIORITY = case(
    (SpeakerCluster.label.isnot(None), 0),
    (SpeakerCluster.promoted_to_profile_id.isnot(None), 0),
    else_=1,
).label("label_priority")
CLUSTER_KEYSET = Keyset(
    [
        _LABEL_PRIORITY,
        SpeakerCluster.member_count,
        SpeakerCluster.quality_score,
        SpeakerCluster.created_at,
        SpeakerCluster.id,
    ],
    ["asc", "desc", "desc", "desc", "desc"],
    [None, "first", "last", "first", None],
)


def _cluster_keys(cluster: SpeakerCluster) -> tuple[Any, ...]:
    """A cluster's keyset values: the label priority computed as the SQL ``CASE`` does."""
    named = cluster.label is not None or cluster.promoted_to_profile_id is not None
    return (
        0 if named else 1,
        cluster.member_count,
        cluster.quality_score,
        cluster.created_at,
        cluster.id,
    )


def list_clusters(
    self: "SpeakerClusteringService",
    user_id: int,
    cursor: str | None = None,
    per_page: int = 20,
    has_label: bool | None = None,
    search: str | None = None,
    *,
    organization_id: OrgScope = UNSCOPED,
) -> dict[str, Any]:
    """List the caller's clusters of one tenant, one keyset page at a time, with filtering.

    Args:
        user_id: Owner user ID.
        cursor: The previous page's ``next_cursor`` (``None`` for the first page).
        per_page: Items per page.
        has_label: Filter by whether cluster has a label.
        search: Search in cluster labels.
        organization_id: Active tenant scope, or None for personal scope.
        self: The service instance.

    Returns:
        Dict with items, next_cursor, per_page, the section counts and, on the first page
        only, ``total`` (the filtered count; ``None`` on later pages).

    Raises:
        InvalidCursorError: ``cursor`` is not a cluster cursor (the API answers 422).
    """
    values = CLUSTER_KEYSET.parse(cursor)
    tenant_filters = [SpeakerCluster.user_id == user_id]
    tenant_pred = org_scope_pred(SpeakerCluster.organization_id, organization_id)
    if tenant_pred is not None:
        tenant_filters.append(tenant_pred)
    # Privacy policy (#1280): clusters are voiceprint-derived, so a scope with voiceprints
    # off lists none (they are hidden, not deleted: re-enabling brings them back).
    off_scopes = self._voiceprint_off_scopes(user_id, organization_id)
    if off_scopes:
        tenant_filters.append(self._scope_not_in(SpeakerCluster.organization_id, off_scopes))
    # A cluster is a GROUP. Upload-time clustering keeps a one-speaker cluster per unmatched
    # speaker so a later file can match it, but "Re-cluster All" rebuilds only groups of
    # two or more; listing the singletons made the tab fill up after an upload and empty
    # after a recluster. They stay in the table for matching and are still reviewed in the
    # inbox, which lists every unverified speaker whatever its cluster. A named or promoted
    # cluster is always shown.
    tenant_filters.append(
        (SpeakerCluster.member_count >= 2)
        | SpeakerCluster.label.isnot(None)
        | SpeakerCluster.promoted_to_profile_id.isnot(None)
    )
    query = (
        self.db.query(SpeakerCluster)
        .options(
            subqueryload(SpeakerCluster.promoted_to_profile),
        )
        .filter(*tenant_filters)
    )

    if has_label is True:
        query = query.filter(SpeakerCluster.label.isnot(None))
    elif has_label is False:
        query = query.filter(SpeakerCluster.label.is_(None))

    if search:
        query = query.filter(SpeakerCluster.label.ilike(f"%{escape_like(search)}%", escape="\\"))

    total = query.order_by(None).count() if values is None else None
    if values is not None:
        query = query.filter(CLUSTER_KEYSET.predicate(values))
    query = query.order_by(*CLUSTER_KEYSET.order_by())

    # Counts for section headers (unfiltered by search/has_label) and the last clustering
    # time, in one statement over the tenant's clusters.
    from sqlalchemy import func as sa_func

    is_labeled = (SpeakerCluster.label.isnot(None)) | (
        SpeakerCluster.promoted_to_profile_id.isnot(None)
    )
    labeled_count, unlabeled_count, last_clustered_at = (
        self.db.query(
            sa_func.count().filter(is_labeled),
            sa_func.count().filter(~is_labeled),
            # Most recent cluster update = last time clustering ran
            sa_func.max(SpeakerCluster.updated_at),
        )
        .filter(*tenant_filters)
        .one()
    )
    clusters, next_cursor = split_page(
        query.limit(per_page + 1).all(), per_page, CLUSTER_KEYSET, values=_cluster_keys
    )

    # Batch-query gender composition for this page's clusters. Inferred gender counts
    # only while the member's owner/organization allows it (#1280); a person-confirmed
    # gender always does, so the query keeps the two apart.
    cluster_ids = [int(c.id) for c in clusters]
    gender_by_cluster: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    if cluster_ids:
        from sqlalchemy import func as sa_func

        gender_rows = (
            self.db.query(
                SpeakerClusterMember.cluster_id,
                Speaker.predicted_gender,
                Speaker.gender_confirmed_by_user,
                MediaFile.user_id,
                MediaFile.organization_id,
                sa_func.count().label("cnt"),
            )
            .join(Speaker, SpeakerClusterMember.speaker_id == Speaker.id)
            .join(MediaFile, MediaFile.id == Speaker.media_file_id)
            .filter(SpeakerClusterMember.cluster_id.in_(cluster_ids), available_pred())
            .group_by(
                SpeakerClusterMember.cluster_id,
                Speaker.predicted_gender,
                Speaker.gender_confirmed_by_user,
                MediaFile.user_id,
                MediaFile.organization_id,
            )
            .all()
        )
        for row in gender_rows:
            shown = row[1]
            if shown and not row[2]:
                org = int(row[4]) if row[4] is not None else None
                if not self._privacy.gender_for_scope(int(row[3]), org).enabled:
                    shown = None
            gender_key = shown if shown else "__unknown__"
            gender_by_cluster[int(row[0])][gender_key] += int(row[5])

    items = []
    for cluster in clusters:
        promoted_profile = cluster.promoted_to_profile

        # Generate avatar URL for promoted profiles
        promoted_avatar_url = None
        if promoted_profile and promoted_profile.avatar_path:
            try:
                from app.services.storage.presigned import get_file_url

                promoted_avatar_url = get_file_url(promoted_profile.avatar_path, expires=3600)
            except StorageError:
                logger.debug("Failed to get avatar URL for profile", exc_info=True)

        # Build gender composition from batch query
        cid = int(cluster.id)
        gc = gender_by_cluster.get(cid, {})
        gc_members = []
        for g_key, cnt in gc.items():
            gender_val = None if g_key == "__unknown__" else g_key
            gc_members.extend([{"predicted_gender": gender_val}] * cnt)
        gender_composition = compute_gender_composition(gc_members)

        items.append(
            {
                "uuid": str(cluster.uuid),
                "label": cluster.label,
                "description": cluster.description,
                "user_id": int(cluster.user_id),
                "member_count": int(cluster.member_count or 0),
                "promoted_to_profile_id": cluster.promoted_to_profile_id,
                "promoted_to_profile_uuid": str(promoted_profile.uuid)
                if promoted_profile
                else None,
                "promoted_to_profile_name": promoted_profile.name if promoted_profile else None,
                "promoted_to_profile_avatar_url": promoted_avatar_url,
                "suggested_name": cluster.suggested_name,
                "quality_score": float(cluster.quality_score)
                if cluster.quality_score is not None
                else None,
                "min_similarity": float(cluster.min_similarity)
                if cluster.min_similarity is not None
                else None,
                "separation_score": float(cluster.separation_score)
                if cluster.separation_score is not None
                else None,
                "gender_composition": gender_composition,
                "created_at": cluster.created_at,
                "updated_at": cluster.updated_at,
            }
        )

    return {
        "items": items,
        "total": total,
        "per_page": per_page,
        "next_cursor": next_cursor,
        "labeled_count": labeled_count,
        "unlabeled_count": unlabeled_count,
        "last_clustered_at": last_clustered_at,
    }


#: The inbox order: the biggest cluster first (no cluster last), then the least confident
#: suggestion, then the newest speaker; ``id`` makes it total. NULL placement is the list's own.
INBOX_KEYSET = Keyset(
    [SpeakerCluster.member_count, Speaker.confidence, Speaker.created_at, Speaker.id],
    ["desc", "asc", "desc", "desc"],
    ["last", "last", "first", None],
)


def _inbox_keys(speaker: Speaker) -> tuple[Any, ...]:
    """A speaker's inbox keyset values, read before any privacy redaction touches the row."""
    cluster = speaker.cluster
    return (
        cluster.member_count if cluster is not None else None,
        speaker.confidence,
        speaker.created_at,
        speaker.id,
    )


def unverified_speakers_page(
    db: Session,
    *,
    user_id: int,
    cursor: str | None,
    per_page: int,
    include_quarantined: bool,
    organization_id: OrgScope,
) -> tuple[list[Speaker], str | None, int | None]:
    """``(speakers, next_cursor, total)`` of the caller's unverified, unlinked speakers.

    ``total`` is counted on the first page only (the inbox badge); later pages answer
    ``None``. Speakers verified between two page requests leave the list without shifting
    the next page, which ``OFFSET`` did (the next unreviewed speaker was skipped).

    Raises:
        InvalidCursorError: ``cursor`` is not an inbox cursor (the API answers 422).
    """
    values = INBOX_KEYSET.parse(cursor)
    query = (
        db.query(Speaker)
        # The query joins both tables to filter and sort, so those rows are the eager load:
        # joinedload would join each of them a second time under an alias.
        .options(
            contains_eager(Speaker.media_file),
            contains_eager(Speaker.cluster),
        )
        .filter(
            Speaker.user_id == user_id,
            Speaker.verified.is_(False),
            Speaker.profile_id.is_(None),
        )
        .outerjoin(SpeakerCluster, Speaker.cluster_id == SpeakerCluster.id)
        # `Speaker.media_file_id` is never NULL, so this inner join drops no legitimate row.
        # Applied before the count: filtering the page alone would leak the true total and
        # shorten pages instead of excluding the quarantined speaker from the inbox.
        .join(MediaFile, Speaker.media_file_id == MediaFile.id)
    )
    query = exclude_unavailable(query, include_quarantined=include_quarantined)
    tenant_pred = org_scope_pred(MediaFile.organization_id, organization_id)
    if tenant_pred is not None:
        query = query.filter(tenant_pred)
    total = query.order_by(None).count() if values is None else None
    if values is not None:
        query = query.filter(INBOX_KEYSET.predicate(values))
    rows = query.order_by(*INBOX_KEYSET.order_by()).limit(per_page + 1).all()
    speakers, next_cursor = split_page(rows, per_page, INBOX_KEYSET, values=_inbox_keys)
    return speakers, next_cursor, total


def get_cluster_detail(
    self: "SpeakerClusteringService",
    cluster_uuid: str,
    user_id: int,
    *,
    organization_id: OrgScope = UNSCOPED,
) -> dict[str, Any] | None:
    """Get cluster detail with all members.

    Args:
        cluster_uuid: Cluster UUID.
        user_id: Owner user ID.
        organization_id: Active tenant scope, or None for personal scope.
        self: The service instance.

    Returns:
        Cluster detail dict, or None if not found.
    """
    detail_query = (
        self.db.query(SpeakerCluster)
        .options(
            joinedload(SpeakerCluster.members)
            .joinedload(SpeakerClusterMember.speaker)
            .joinedload(Speaker.media_file),
            joinedload(SpeakerCluster.promoted_to_profile),
        )
        .filter(SpeakerCluster.uuid == cluster_uuid, SpeakerCluster.user_id == user_id)
    )
    detail_pred = org_scope_pred(SpeakerCluster.organization_id, organization_id)
    if detail_pred is not None:
        detail_query = detail_query.filter(detail_pred)
    cluster = detail_query.first()
    if not cluster:
        return None

    # Privacy policy (#1280): a cluster of a scope with voiceprints off is hidden, and
    # answers exactly like a missing one.
    if not self._privacy.voiceprints_for_scope(user_id, cluster.organization_id).enabled:
        return None

    # A member whose file is unavailable (trashed or quarantined) is not listed: its row
    # would name the file (uuid, title) that every other read surface hides.
    members = [
        m
        for m in cluster.members
        if m.speaker and m.speaker.media_file and not is_unavailable(m.speaker.media_file)
    ]
    member_speakers = [m.speaker for m in members if m.speaker]
    redact_speaker_rows(self._privacy, member_speakers)

    # Which members have transcript segments (= playable via source media URL + seek to
    # segment timestamps). Existence only: one index probe per member, where counting read
    # every segment of every member.
    member_speaker_ids = [int(m.speaker.id) for m in members if m.speaker]
    members_with_segments: set[int] = set()
    if member_speaker_ids:
        has_segment = exists().where(TranscriptSegment.speaker_id == Speaker.id)
        members_with_segments = {
            int(sid)
            for sid in self.db.scalars(
                select(Speaker.id).where(Speaker.id.in_(member_speaker_ids), has_segment)
            )
        }

    member_items = []
    for m in members:
        speaker = m.speaker
        if not speaker:
            continue

        media_file = speaker.media_file

        # `redact_speaker_rows` above already withheld an inferred gender and its
        # confidence the policy forbids, so these reads are the policy-filtered values.
        gender_conf = (
            speaker.attribute_confidence.get("gender") if speaker.attribute_confidence else None
        )

        member_items.append(
            {
                "uuid": str(m.uuid),
                "speaker_uuid": str(speaker.uuid),
                "speaker_name": speaker.name,
                "display_name": speaker.display_name,
                "suggested_name": speaker.suggested_name,
                "media_file_uuid": str(media_file.uuid) if media_file else None,
                "media_file_title": (
                    media_file.title or media_file.filename if media_file else None
                ),
                "confidence": float(m.confidence or 0.0),
                "margin": float(m.margin) if m.margin is not None else None,
                "verified": bool(speaker.verified),
                "predicted_gender": speaker.predicted_gender,
                "predicted_age_range": speaker.predicted_age_range,
                "gender_confidence": float(gender_conf) if gender_conf is not None else None,
                "gender_confirmed_by_user": bool(speaker.gender_confirmed_by_user),
                "has_audio_clip": int(speaker.id) in members_with_segments,
                "created_at": m.created_at,
            }
        )

    gender_composition = compute_gender_composition(member_items)
    promoted_profile = cluster.promoted_to_profile

    return {
        "uuid": str(cluster.uuid),
        "label": cluster.label,
        "description": cluster.description,
        "user_id": int(cluster.user_id),
        "member_count": int(cluster.member_count or 0),
        "promoted_to_profile_id": cluster.promoted_to_profile_id,
        "promoted_to_profile_uuid": str(promoted_profile.uuid) if promoted_profile else None,
        "promoted_to_profile_name": promoted_profile.name if promoted_profile else None,
        "suggested_name": cluster.suggested_name,
        "quality_score": float(cluster.quality_score)
        if cluster.quality_score is not None
        else None,
        "min_similarity": float(cluster.min_similarity)
        if cluster.min_similarity is not None
        else None,
        "separation_score": float(cluster.separation_score)
        if cluster.separation_score is not None
        else None,
        "gender_composition": gender_composition,
        "created_at": cluster.created_at,
        "updated_at": cluster.updated_at,
        "members": member_items,
    }
