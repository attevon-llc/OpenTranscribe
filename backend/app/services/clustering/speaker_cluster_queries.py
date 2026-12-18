"""Speaker-cluster reads and writes behind the cluster endpoints.

The endpoints decide tenancy (``file_ids_in_scope``, ``org_scope_pred``) and pass it in as SQL
criteria. Functions take a ``Session`` and plain arguments and never commit.
"""

from collections.abc import Collection
from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnExpressionArgument
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.core.tenancy import UNSCOPED
from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.transcript_segment import TranscriptSegment
from app.services.access.permission_queries import org_scope_pred


def speaker_of_user_by_uuid(db: Session, speaker_uuid: str, user_id: int) -> Speaker | None:
    """Return the user's speaker with ``speaker_uuid``, or None."""
    return (
        db.query(Speaker).filter(Speaker.uuid == speaker_uuid, Speaker.user_id == user_id).first()
    )


def longest_segment_of_speaker(db: Session, speaker_id: int) -> TranscriptSegment | None:
    """The speaker's longest segment; equal durations rank by id (storage order is unstable)."""
    return (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.speaker_id == speaker_id)
        .order_by(
            (TranscriptSegment.end_time - TranscriptSegment.start_time).desc(),
            TranscriptSegment.id,
        )
        .first()
    )


def cluster_matching(
    db: Session, criteria: Sequence[ColumnExpressionArgument[bool]]
) -> SpeakerCluster | None:
    """The first cluster satisfying every criterion (callers pass uuid, owner and tenant)."""
    return db.query(SpeakerCluster).filter(*criteria).first()


def dissolve_cluster_membership(db: Session, cluster_id: int) -> None:
    """Reset members' ``cluster_id`` and drop the membership rows; no commit.

    The cluster row and its centroid are removed afterwards by ``speaker_cleanup``.
    """
    db.query(Speaker).filter(Speaker.cluster_id == cluster_id).update({"cluster_id": None})
    db.query(SpeakerClusterMember).filter(SpeakerClusterMember.cluster_id == cluster_id).delete(
        synchronize_session=False
    )


def scoped_cluster_query(
    db: Session, cluster_uuid: str, user_id: int, organization_id: OrgScope = UNSCOPED
) -> Query[SpeakerCluster]:
    """The caller's cluster ``cluster_uuid``, restricted to one tenant.

    ``organization_id``: int = that org, None = personal clusters only, ``UNSCOPED`` = no
    tenant gate (background/legacy callers). Returned as a query so a caller can lock it.
    """
    query = db.query(SpeakerCluster).filter(
        SpeakerCluster.uuid == cluster_uuid, SpeakerCluster.user_id == user_id
    )
    pred = org_scope_pred(SpeakerCluster.organization_id, organization_id)
    return query.filter(pred) if pred is not None else query


def clusters_of_user_by_uuids(
    db: Session, cluster_uuids: Collection[str], user_id: int
) -> dict[str, SpeakerCluster]:
    """The user's clusters with these uuids, keyed by uuid, in one statement."""
    if not cluster_uuids:
        return {}
    rows = (
        db.query(SpeakerCluster)
        .filter(SpeakerCluster.uuid.in_(list(cluster_uuids)), SpeakerCluster.user_id == user_id)
        .all()
    )
    return {str(row.uuid): row for row in rows}


def unlink_speakers_from_clusters(db: Session, cluster_ids: Collection[int]) -> None:
    """Clear ``cluster_id`` of every speaker in these clusters; no commit."""
    if cluster_ids:
        db.query(Speaker).filter(Speaker.cluster_id.in_(list(cluster_ids))).update(
            {"cluster_id": None}, synchronize_session="auto"
        )


def member_speaker_ids_by_cluster(
    db: Session, cluster_ids: Collection[int]
) -> dict[int, list[int]]:
    """The member speaker ids of each cluster, one statement for all of them."""
    members: dict[int, list[int]] = {int(c): [] for c in cluster_ids}
    if not members:
        return members
    rows = (
        db.query(SpeakerClusterMember.cluster_id, SpeakerClusterMember.speaker_id)
        .filter(SpeakerClusterMember.cluster_id.in_(list(members)))
        .all()
    )
    for cluster_id, speaker_id in rows:
        members[int(cluster_id)].append(int(speaker_id))
    return members


def cluster_member_rows(db: Session, cluster_id: int) -> list[SpeakerClusterMember]:
    """Every membership row of one cluster."""
    return (
        db.query(SpeakerClusterMember).filter(SpeakerClusterMember.cluster_id == cluster_id).all()
    )


def cluster_member_rows_with_speakers(db: Session, cluster_id: int) -> list[SpeakerClusterMember]:
    """The cluster's membership rows with each ``speaker`` loaded in the same statement."""
    return (
        db.query(SpeakerClusterMember)
        .options(joinedload(SpeakerClusterMember.speaker))
        .filter(SpeakerClusterMember.cluster_id == cluster_id)
        .all()
    )


def cluster_member_speaker_ids(
    db: Session, cluster_id: int, among: Collection[int] | None = None
) -> set[int]:
    """The speaker ids that are members of the cluster (only those in ``among``, when given)."""
    query = db.query(SpeakerClusterMember.speaker_id).filter(
        SpeakerClusterMember.cluster_id == cluster_id
    )
    if among is not None:
        query = query.filter(SpeakerClusterMember.speaker_id.in_(list(among)))
    return {int(r[0]) for r in query.all()}


def speakers_of_user_by_uuids(
    db: Session, speaker_uuids: Collection[str], user_id: int, media_file_ids: Any
) -> list[Speaker]:
    """The user's speakers with these uuids whose file is in ``media_file_ids`` (a subquery)."""
    return (
        db.query(Speaker)
        .filter(
            Speaker.uuid.in_(list(speaker_uuids)),
            Speaker.user_id == user_id,
            Speaker.media_file_id.in_(media_file_ids),
        )
        .all()
    )


def organization_ids_of_files(db: Session, media_file_ids: Collection[int]) -> set[int | None]:
    """The distinct tenants (``None`` = personal) of these files."""
    if not media_file_ids:
        return set()
    rows = (
        db.query(MediaFile.organization_id)
        .filter(MediaFile.id.in_(list(media_file_ids)))
        .distinct()
        .all()
    )
    return {int(r[0]) if r[0] is not None else None for r in rows}


def tenants_with_clusters_or_speakers(db: Session, user_id: int) -> set[int | None]:
    """Every tenant (``None`` = personal) in which the user has a cluster or a speaker."""
    cluster_scopes = (
        db.query(SpeakerCluster.organization_id)
        .filter(SpeakerCluster.user_id == user_id)
        .distinct()
        .all()
    )
    speaker_scopes = (
        db.query(MediaFile.organization_id)
        .join(Speaker, Speaker.media_file_id == MediaFile.id)
        .filter(Speaker.user_id == user_id)
        .distinct()
        .all()
    )
    return {(int(r[0]) if r[0] is not None else None) for r in (*cluster_scopes, *speaker_scopes)}
