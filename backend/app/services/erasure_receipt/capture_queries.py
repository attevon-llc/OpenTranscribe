"""The statements behind the erasure capture: what a subject owns, read before it is destroyed.

Split from ``capture`` (which turns these rows into the plain ``Captured`` record) so every
statement lives in the repository layer. Every function takes the session as its first parameter,
reads only and never commits; ``scope`` decides whose rows are named.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select

from app.models.content_hold import ContentHold
from app.models.media import MediaFile
from app.models.privacy_export import PrivacyExport
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerClusterMember
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.services.erasure_receipt.types import ErasureScope
from app.services.erasure_receipt.types import HeldVoices
from app.services.holds.hold_guard_queries import held_pred

if TYPE_CHECKING:
    from typing import Any

    from sqlalchemy import Select
    from sqlalchemy.orm import Session

_PATH_COLUMNS = (MediaFile.storage_path, MediaFile.thumbnail_path, MediaFile.playback_path)


def _file_filter(scope: ErasureScope) -> ColumnElement[bool]:
    if scope.kind == "user":
        return MediaFile.user_id == scope.user_id
    if scope.kind == "org_member":
        return (MediaFile.user_id == scope.user_id) & (
            MediaFile.organization_id == scope.organization_id
        )
    if scope.kind == "organization":
        return MediaFile.organization_id == scope.organization_id
    return MediaFile.id.in_(scope.file_ids)


def _owner_filter(
    model: type[SpeakerProfile] | type[SpeakerCluster], scope: ErasureScope
) -> ColumnElement[bool] | None:
    """Profiles and clusters: owned by the user (and tenant) or by the organization."""
    if scope.kind == "user":
        return model.user_id == scope.user_id
    if scope.kind == "org_member":
        return (model.user_id == scope.user_id) & (model.organization_id == scope.organization_id)
    if scope.kind == "organization":
        return model.organization_id == scope.organization_id
    return None


def _held_files() -> Select[tuple[int]]:
    return select(MediaFile.id).where(held_pred())


def profile_keeps_held_voice() -> ColumnElement[bool]:
    """EXISTS a speaker of a held file linked to the enclosing query's ``SpeakerProfile``.

    Deleting such a profile would unlink the speaker (``speaker.profile_id`` is ``ON DELETE SET
    NULL``), rewriting the identity of a file the hold freezes: it is kept until the hold lifts.
    The privacy purge's twin is ``purge_file_guard_queries.profile_keeps_protected_voice``.
    """
    return exists().where(
        Speaker.profile_id == SpeakerProfile.id, Speaker.media_file_id.in_(_held_files())
    )


def _held_speaker_filter(scope: ErasureScope) -> ColumnElement[bool]:
    """Speakers of held files whose voiceprint document the scope's stamp would reach."""
    in_scope = Speaker.media_file_id.in_(_held_files().where(_file_filter(scope)))
    if scope.kind == "user":
        return or_(
            in_scope, (Speaker.user_id == scope.user_id) & Speaker.media_file_id.in_(_held_files())
        )
    if scope.kind == "org_member":
        org_held = _held_files().where(MediaFile.organization_id == scope.organization_id)
        return or_(
            in_scope, (Speaker.user_id == scope.user_id) & Speaker.media_file_id.in_(org_held)
        )
    return in_scope


def held_voices(db: Session, scope: ErasureScope) -> HeldVoices:
    """What a legal hold keeps of the scope's voiceprints (Art. 17(3)(e), the hold freeze).

    The speakers of held files; the scope's profiles linked to one of them; the scope's clusters
    with one of them as a member or promoted to a kept profile.
    """
    speakers = db.execute(select(Speaker.id, Speaker.uuid).where(_held_speaker_filter(scope))).all()
    if not speakers:
        return HeldVoices()
    speaker_ids = [int(r.id) for r in speakers]
    profiles: list[tuple[int, str]] = []
    clusters: list[str] = []
    profile_scope = _owner_filter(SpeakerProfile, scope)
    if profile_scope is not None:
        profiles = [
            (int(r.id), str(r.uuid))
            for r in db.execute(
                select(SpeakerProfile.id, SpeakerProfile.uuid).where(
                    profile_scope, profile_keeps_held_voice()
                )
            )
        ]
    cluster_scope = _owner_filter(SpeakerCluster, scope)
    if cluster_scope is not None:
        holds_voice = or_(
            exists().where(
                SpeakerClusterMember.cluster_id == SpeakerCluster.id,
                SpeakerClusterMember.speaker_id.in_(speaker_ids),
            ),
            exists().where(Speaker.cluster_id == SpeakerCluster.id, Speaker.id.in_(speaker_ids)),
            SpeakerCluster.promoted_to_profile_id.in_([pid for pid, _ in profiles]),
        )
        clusters = [
            str(u)
            for u in db.execute(
                select(SpeakerCluster.uuid).where(cluster_scope, holds_voice)
            ).scalars()
        ]
    return HeldVoices(
        speaker_uuids=tuple(str(r.uuid) for r in speakers),
        profile_uuids=tuple(u for _, u in profiles),
        cluster_uuids=tuple(clusters),
    )


def scope_files(db: Session, scope: ErasureScope) -> list[Row[Any]]:
    """``(id, uuid, storage_path, thumbnail_path, playback_path)`` of every file the scope names."""
    return list(
        db.execute(select(MediaFile.id, MediaFile.uuid, *_PATH_COLUMNS).where(_file_filter(scope)))
    )


def speakers_of_files(db: Session, file_ids: list[int]) -> list[Row[Any]]:
    """``(id, uuid)`` of the speakers of these files."""
    return list(
        db.execute(select(Speaker.id, Speaker.uuid).where(Speaker.media_file_id.in_(file_ids)))
    )


def profile_uuids(db: Session, scope: ErasureScope) -> list[str]:
    """The uuids of the scope's speaker profiles (none for a scope that owns none)."""
    condition = _owner_filter(SpeakerProfile, scope)
    if condition is None:
        return []
    return [str(u) for u in db.scalars(select(SpeakerProfile.uuid).where(condition))]


def cluster_uuids(db: Session, scope: ErasureScope) -> list[str]:
    """The uuids of the scope's speaker clusters (none for a scope that owns none)."""
    condition = _owner_filter(SpeakerCluster, scope)
    if condition is None:
        return []
    return [str(u) for u in db.scalars(select(SpeakerCluster.uuid).where(condition))]


def avatar_paths(db: Session, scope: ErasureScope) -> list[str]:
    """The avatar keys of the scope's profiles that no held voice keeps."""
    condition = _owner_filter(SpeakerProfile, scope)
    if condition is None:
        return []
    return [
        str(p)
        for p in db.scalars(
            select(SpeakerProfile.avatar_path).where(
                condition,
                SpeakerProfile.avatar_path.is_not(None),
                ~profile_keeps_held_voice(),
            )
        )
        if p
    ]


def org_hold_active(db: Session, organization_id: int | None) -> bool:
    """Whether the organization has an unreleased hold of its own."""
    return bool(
        db.scalar(
            select(
                exists().where(
                    ContentHold.organization_id == organization_id,
                    ContentHold.released_at.is_(None),
                )
            )
        )
    )


def files_under_prefix(db: Session, prefix: str, erased_file_ids: list[int]) -> list[Row[Any]]:
    """``(id, *paths)`` of the files NOT being erased whose object keys sit under ``prefix``."""
    under = or_(*(col.startswith(prefix, autoescape=True) for col in _PATH_COLUMNS))
    query = select(MediaFile.id, *_PATH_COLUMNS).where(under)
    if erased_file_ids:
        query = query.where(MediaFile.id.not_in(erased_file_ids))
    return list(db.execute(query))


def avatars_under_prefix(
    db: Session, prefix: str, erased_profile_uuids: list[str]
) -> list[Row[Any]]:
    """``(uuid, avatar_path)`` of the profiles NOT being erased whose avatar sits under ``prefix``."""
    query = select(SpeakerProfile.uuid, SpeakerProfile.avatar_path).where(
        SpeakerProfile.avatar_path.startswith(prefix, autoescape=True)
    )
    if erased_profile_uuids:
        query = query.where(
            SpeakerProfile.uuid.not_in([uuid_pkg.UUID(u) for u in erased_profile_uuids])
        )
    return list(db.execute(query))


def user_uuid(db: Session, user_id: int) -> uuid_pkg.UUID | None:
    """The account's public uuid, or ``None``."""
    found: uuid_pkg.UUID | None = db.scalar(select(User.uuid).where(User.id == user_id))
    return found


def user_email(db: Session, user_id: int) -> str | None:
    """The account's address, or ``None``."""
    found: str | None = db.scalar(select(User.email).where(User.id == user_id))
    return found


def member_export_keys(db: Session, user_id: int, organization_id: int | None) -> list[str]:
    """The object keys of the user's export archives stamped with this organization."""
    return [
        str(k)
        for k in db.scalars(
            select(PrivacyExport.object_key).where(
                PrivacyExport.user_id == user_id,
                PrivacyExport.organization_id == organization_id,
                PrivacyExport.object_key.is_not(None),
            )
        )
    ]
