"""Statements behind ``speaker_cleanup``: what a speaker change leaves stale, and the repairs.

Functions take a ``Session`` and plain arguments and never commit.
"""

from collections.abc import Collection
from collections.abc import Iterable
from typing import Any

from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.speaker import SpeakerProfile


def clusters_holding_speakers(db: Session, speaker_ids: Iterable[int]) -> set[str]:
    """UUIDs of the clusters that count one of these speakers as a member.

    Reads both representations of membership: the ``speaker_cluster_member`` rows the centroid
    is computed from and ``Speaker.cluster_id``, and only clusters of the speaker's own owner.
    Column-only query, no ORM instance escapes.
    """
    ids = sorted({int(i) for i in speaker_ids})
    if not ids:
        return set()
    member_of = (
        db.query(SpeakerClusterMember.cluster_id)
        .filter(SpeakerClusterMember.speaker_id.in_(ids))
        .scalar_subquery()
    )
    rows = (
        db.query(SpeakerCluster.uuid)
        .join(Speaker, Speaker.user_id == SpeakerCluster.user_id)
        .filter(
            Speaker.id.in_(ids),
            or_(SpeakerCluster.id.in_(member_of), SpeakerCluster.id == Speaker.cluster_id),
        )
        .distinct()
        .all()
    )
    return {str(row[0]) for row in rows}


def speaker_impact_rows(db: Session, speaker_ids: Collection[int]) -> list[Any]:
    """``(uuid, owner id, profile id, file id)`` of each of these speakers."""
    return (
        db.query(Speaker.uuid, Speaker.user_id, Speaker.profile_id, Speaker.media_file_id)
        .filter(Speaker.id.in_(list(speaker_ids)))
        .all()
    )


def clusters_of_owners(
    db: Session, cluster_uuids: Collection[str], owner_ids: Collection[int]
) -> list[SpeakerCluster]:
    """The clusters with these uuids that belong to one of these owners."""
    return (
        db.query(SpeakerCluster)
        .filter(
            SpeakerCluster.uuid.in_(sorted(cluster_uuids)),
            SpeakerCluster.user_id.in_(sorted(owner_ids)),
        )
        .all()
    )


def member_counts_by_cluster(db: Session, cluster_ids: Collection[int]) -> dict[int, int]:
    """How many membership rows each cluster has (0 for a cluster with none)."""
    counts = {int(c): 0 for c in cluster_ids}
    if not counts:
        return counts
    rows = (
        db.query(SpeakerClusterMember.cluster_id, func.count(SpeakerClusterMember.id))
        .filter(SpeakerClusterMember.cluster_id.in_(list(counts)))
        .group_by(SpeakerClusterMember.cluster_id)
        .all()
    )
    for cluster_id, count in rows:
        counts[int(cluster_id)] = int(count)
    return counts


def profile_uuids_by_id(db: Session, profile_ids: Collection[int]) -> dict[int, str]:
    """The public uuid of each of these profiles that still exists."""
    rows = (
        db.query(SpeakerProfile.id, SpeakerProfile.uuid)
        .filter(SpeakerProfile.id.in_(list(profile_ids)))
        .all()
    )
    return {int(pid): str(puuid) for pid, puuid in rows}


def reset_profile_embedding_counts(db: Session, profile_ids: Collection[int]) -> None:
    """Zero ``embedding_count`` on these profiles (their embedding could not be rebuilt)."""
    if profile_ids:
        db.query(SpeakerProfile).filter(SpeakerProfile.id.in_(list(profile_ids))).update(
            {SpeakerProfile.embedding_count: 0}
        )


def file_reindex_rows(db: Session, media_file_ids: Collection[int]) -> list[Any]:
    """``(file id, file uuid, owner id)`` of each of these files."""
    return (
        db.query(MediaFile.id, MediaFile.uuid, MediaFile.user_id)
        .filter(MediaFile.id.in_(sorted(media_file_ids)))
        .all()
    )


def speaker_label_rows(db: Session, speaker_ids: Collection[int]) -> list[Any]:
    """``(uuid, profile id, profile uuid, verified, display name)`` of each of these speakers."""
    return (
        db.query(
            Speaker.uuid,
            Speaker.profile_id,
            SpeakerProfile.uuid,
            Speaker.verified,
            Speaker.display_name,
        )
        .outerjoin(SpeakerProfile, SpeakerProfile.id == Speaker.profile_id)
        .filter(Speaker.id.in_(sorted(speaker_ids)))
        .all()
    )


def members_linked_to_other_profiles(
    db: Session, cluster_id: int, promoted_profile_id: int | None
) -> list[int]:
    """Members of the cluster (either representation) linked to a profile other than its own."""
    member_of = (
        db.query(SpeakerClusterMember.speaker_id)
        .filter(SpeakerClusterMember.cluster_id == cluster_id)
        .scalar_subquery()
    )
    rows = (
        db.query(Speaker.id)
        .filter(
            or_(Speaker.id.in_(member_of), Speaker.cluster_id == cluster_id),
            Speaker.profile_id.isnot(None),
            Speaker.profile_id != promoted_profile_id,
        )
        .all()
    )
    return [int(r[0]) for r in rows]


def delete_cluster_members(db: Session, cluster_id: int, speaker_ids: Collection[int]) -> None:
    """Delete these speakers' membership rows of the cluster; no commit."""
    db.query(SpeakerClusterMember).filter(
        SpeakerClusterMember.cluster_id == cluster_id,
        SpeakerClusterMember.speaker_id.in_(list(speaker_ids)),
    ).delete(synchronize_session="fetch")


def clear_speakers_cluster(db: Session, cluster_id: int, speaker_ids: Collection[int]) -> None:
    """Null ``Speaker.cluster_id`` of these speakers where it is this cluster; no commit."""
    db.query(Speaker).filter(
        Speaker.id.in_(list(speaker_ids)), Speaker.cluster_id == cluster_id
    ).update({Speaker.cluster_id: None}, synchronize_session="fetch")


def remaining_member_ids(db: Session, cluster_id: int, leaving: Collection[int]) -> list[int]:
    """Speaker ids that stay members of the cluster once ``leaving`` are removed."""
    rows = (
        db.query(SpeakerClusterMember.speaker_id)
        .filter(
            SpeakerClusterMember.cluster_id == cluster_id,
            SpeakerClusterMember.speaker_id.notin_(list(leaving)),
        )
        .all()
    )
    return [int(r[0]) for r in rows]
