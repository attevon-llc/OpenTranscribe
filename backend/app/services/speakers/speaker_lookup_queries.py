"""Row lookups the speaker endpoints share: one speaker, profile, file or match at a time.

A file's tenant is ``permission_queries.file_organization_id`` and a file row is
``file_route_queries.get_file_by_id``; they are not repeated here. Functions take a ``Session``
and plain arguments and never commit; the caller owns the transaction. Lookups that are tenant-scoped take the file's ``organization_id`` (``None`` =
personal) and apply ``org_stamp_is``, so a profile of another tenant is never found.
"""

from collections.abc import Collection
from typing import Any

from sqlalchemy import ColumnExpressionArgument
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.prompt import UserSetting
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.speaker import SpeakerMatch
from app.models.speaker import SpeakerProfile
from app.models.transcript_segment import TranscriptSegment
from app.utils.db_helpers import org_stamp_is


def speaker_by_id(db: Session, speaker_id: int) -> Speaker | None:
    """One speaker by primary key, or None."""
    return db.query(Speaker).filter(Speaker.id == speaker_id).first()


def speakers_by_id(db: Session, speaker_ids: Collection[int]) -> dict[int, Speaker]:
    """The speakers with these ids, keyed by id."""
    rows = db.query(Speaker).filter(Speaker.id.in_(list(speaker_ids))).all()
    return {int(row.id): row for row in rows}


def speaker_file_id(db: Session, speaker_id: int) -> int | None:
    """The id of the file a speaker belongs to."""
    value = db.query(Speaker.media_file_id).filter(Speaker.id == speaker_id).scalar()
    return None if value is None else int(value)


def speaker_labels_for_profile(db: Session, profile_id: int) -> list[tuple[Any, Any]]:
    """``(uuid, display_name)`` of every speaker linked to the profile."""
    rows = (
        db.query(Speaker.uuid, Speaker.display_name).filter(Speaker.profile_id == profile_id).all()
    )
    return [(row[0], row[1]) for row in rows]


def file_filename(db: Session, media_file_id: int) -> str | None:
    """A file's ``filename``, or None when the file does not exist."""
    row = db.query(MediaFile.filename).filter(MediaFile.id == media_file_id).first()
    return None if row is None else str(row[0])


def file_uuid(db: Session, media_file_id: int) -> str | None:
    """A file's public uuid, or None when the file does not exist."""
    row = db.query(MediaFile.uuid).filter(MediaFile.id == media_file_id).first()
    return None if row is None else str(row[0])


def file_organization_ids(db: Session, media_file_ids: Collection[int]) -> dict[int, int | None]:
    """The tenant (``None`` = personal) of each of these files, keyed by file id."""
    rows = (
        db.query(MediaFile.id, MediaFile.organization_id)
        .filter(MediaFile.id.in_(list(media_file_ids)))
        .all()
    )
    return {int(fid): (int(org) if org is not None else None) for fid, org in rows}


def file_owner_and_organization(db: Session, media_file_id: int) -> tuple[int, int | None] | None:
    """``(owner id, organization id)`` of a file, or None when it does not exist."""
    row = (
        db.query(MediaFile.user_id, MediaFile.organization_id)
        .filter(MediaFile.id == media_file_id)
        .first()
    )
    return None if row is None else (int(row[0]), None if row[1] is None else int(row[1]))


def file_uuids_by_id(db: Session, media_file_ids: Collection[int]) -> dict[int, str]:
    """The public uuid of each of these files, keyed by file id."""
    rows = (
        db.query(MediaFile.id, MediaFile.uuid).filter(MediaFile.id.in_(list(media_file_ids))).all()
    )
    return {int(row[0]): str(row[1]) for row in rows}


def user_setting_values(db: Session, user_id: int, keys: Collection[str]) -> dict[str, Any]:
    """The user's stored value for each of these setting keys (absent keys are left out)."""
    rows = (
        db.query(UserSetting.setting_key, UserSetting.setting_value)
        .filter(UserSetting.user_id == user_id, UserSetting.setting_key.in_(list(keys)))
        .all()
    )
    return {row[0]: row[1] for row in rows}


def profile_by_id(db: Session, profile_id: int) -> SpeakerProfile | None:
    """One profile by primary key, or None."""
    return db.query(SpeakerProfile).filter(SpeakerProfile.id == profile_id).first()


def profile_name(db: Session, profile_id: int) -> str | None:
    """A profile's name, or None when the profile does not exist."""
    value = db.query(SpeakerProfile.name).filter(SpeakerProfile.id == profile_id).scalar()
    return None if value is None else str(value)


def profile_name_and_uuid(db: Session, profile_id: int) -> Any:
    """``(name, uuid)`` of a profile, or None."""
    return (
        db.query(SpeakerProfile.name, SpeakerProfile.uuid)
        .filter(SpeakerProfile.id == profile_id)
        .first()
    )


def profile_uuid(db: Session, profile_id: int) -> str | None:
    """A profile's public uuid, or None when the profile does not exist."""
    found = db.query(SpeakerProfile.uuid).filter(SpeakerProfile.id == profile_id).scalar()
    return None if found is None else str(found)


def owned_profile_in_scope(
    db: Session, profile_id: int, user_id: int, scope: ColumnExpressionArgument[bool]
) -> SpeakerProfile | None:
    """The user's own profile ``profile_id`` when it also satisfies the tenant ``scope``."""
    return (
        db.query(SpeakerProfile)
        .filter(SpeakerProfile.id == profile_id, SpeakerProfile.user_id == user_id, scope)
        .first()
    )


def profile_by_exact_name(
    db: Session,
    user_id: int,
    name: str,
    organization_id: int | None,
    *,
    excluding_profile_id: int | None = None,
) -> SpeakerProfile | None:
    """The user's profile with exactly this name in the tenant (names are unique per tenant).

    ``excluding_profile_id`` leaves one profile out, so a rename does not collide with itself.
    """
    query = db.query(SpeakerProfile).filter(
        SpeakerProfile.user_id == user_id,
        SpeakerProfile.name == name,
        org_stamp_is(SpeakerProfile.organization_id, organization_id),
    )
    if excluding_profile_id is not None:
        query = query.filter(SpeakerProfile.id != excluding_profile_id)
    return query.first()


def profile_by_name_pattern(
    db: Session, user_id: int, pattern: str, organization_id: int | None
) -> SpeakerProfile | None:
    """The user's profile whose name matches ``pattern`` (SQL ``ILIKE``) in the tenant."""
    return (
        db.query(SpeakerProfile)
        .filter(
            SpeakerProfile.user_id == user_id,
            SpeakerProfile.name.ilike(pattern),
            org_stamp_is(SpeakerProfile.organization_id, organization_id),
        )
        .first()
    )


def clusters_promoted_to_holding(db: Session, profile_id: int, speaker_id: int) -> list[Any]:
    """The clusters promoted to ``profile_id`` that count this speaker as a member."""
    member_of = (
        db.query(SpeakerClusterMember.cluster_id)
        .filter(SpeakerClusterMember.speaker_id == speaker_id)
        .scalar_subquery()
    )
    cluster_id = db.query(Speaker.cluster_id).filter(Speaker.id == speaker_id).scalar_subquery()
    clusters: list[Any] = (
        db.query(SpeakerCluster)
        .filter(
            SpeakerCluster.promoted_to_profile_id == profile_id,
            or_(SpeakerCluster.id.in_(member_of), SpeakerCluster.id == cluster_id),
        )
        .all()
    )
    return clusters


def speaker_match_for_pair(
    db: Session, smaller_speaker_id: int, larger_speaker_id: int
) -> SpeakerMatch | None:
    """The stored match for a speaker pair (ids ordered smaller first)."""
    return (
        db.query(SpeakerMatch)
        .filter(
            SpeakerMatch.speaker1_id == smaller_speaker_id,
            SpeakerMatch.speaker2_id == larger_speaker_id,
        )
        .first()
    )


def reassign_transcript_segments(db: Session, from_speaker_id: int, to_speaker_id: int) -> None:
    """Point every transcript segment of ``from_speaker_id`` at ``to_speaker_id``; no commit."""
    db.query(TranscriptSegment).filter(TranscriptSegment.speaker_id == from_speaker_id).update(
        {"speaker_id": to_speaker_id}
    )
