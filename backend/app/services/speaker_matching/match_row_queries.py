"""Row reads behind speaker matching: counts, a speaker's file, a profile's occurrences.

Functions take a ``Session`` and plain arguments and never commit. Single-row lookups by key
(a speaker, a profile, a stored pair) are in ``services/speakers/speaker_lookup_queries``.
"""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.engine import Row
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.core.tenancy import OrgScope
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.access.permission_queries import org_scope_pred
from app.services.files.file_availability import exclude_unavailable


def profile_member_count(db: Session, profile_id: int) -> int:
    """How many speakers are linked to the profile."""
    return int(
        db.query(func.count(Speaker.id)).filter(Speaker.profile_id == profile_id).scalar() or 0
    )


def existing_speaker_ids(db: Session, speaker_ids: Collection[int]) -> set[int]:
    """The ids among ``speaker_ids`` that name a speaker row."""
    rows = db.query(Speaker.id).filter(Speaker.id.in_(list(speaker_ids))).all()
    return {int(r[0]) for r in rows}


def speaker_file_row(db: Session, speaker_id: int) -> Row[tuple[int, int, int | None]] | None:
    """``(file id, file owner id, file organization id)`` of the file a speaker belongs to."""
    return (
        db.query(MediaFile.id, MediaFile.user_id, MediaFile.organization_id)
        .join(Speaker, Speaker.media_file_id == MediaFile.id)
        .filter(Speaker.id == speaker_id)
        .first()
    )


def profile_tenant_and_uuid(db: Session, profile_id: int) -> Row[tuple[int | None, UUID]] | None:
    """``(organization id, uuid)`` of a profile, or None."""
    return (
        db.query(SpeakerProfile.organization_id, SpeakerProfile.uuid)
        .filter(SpeakerProfile.id == profile_id)
        .first()
    )


def speaker_uuid(db: Session, speaker_id: int) -> str | None:
    """A speaker's public uuid, or None."""
    value = db.query(Speaker.uuid).filter(Speaker.id == speaker_id).scalar()
    return None if value is None else str(value)


def profile_occurrence_speakers(
    db: Session,
    profile_id: int,
    user_id: int,
    organization_id: OrgScope,
    include_quarantined: bool,
) -> list[Speaker]:
    """The user's speakers linked to a profile, with their files, in one tenant.

    ``Speaker.media_file_id`` is never NULL, so the inner join to ``MediaFile`` drops no
    legitimate row; it lets the availability filter (a taken-down file's speaker stays out of
    the occurrence list) and the tenant predicate run on the file.
    """
    query = (
        db.query(Speaker)
        .join(MediaFile, Speaker.media_file_id == MediaFile.id)
        .filter(Speaker.profile_id == profile_id, Speaker.user_id == user_id)
        .options(selectinload(Speaker.media_file))
    )
    query = exclude_unavailable(query, include_quarantined=include_quarantined)
    tenant_pred = org_scope_pred(MediaFile.organization_id, organization_id)
    if tenant_pred is not None:
        query = query.filter(tenant_pred)
    return query.all()
