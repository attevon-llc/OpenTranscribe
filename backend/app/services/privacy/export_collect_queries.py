"""SQL the export builder reads a person's data with (issues #1132, #796).

The repository layer for ``services/privacy/export/collect.py``. Every list is keyset-paged by
primary key (``WHERE id > :after ORDER BY id LIMIT :n``, PostgreSQL docs "LIMIT and OFFSET": an
``OFFSET`` still computes the skipped rows) and every lookup for a page of parents is ONE
``IN`` query, never one per row. Helpers never commit. Plans are pinned by
``tests/unit/privacy/test_privacy_export_query_plans.py``.

A file is unavailable (trashed or quarantined) through the one availability rule
(``services/file_availability``); nothing here reads those flags itself. ``organization_id`` limits
a read to rows stamped with that organization (an organization-member export); ``None`` is the
whole account.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections import defaultdict
from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import Select
from sqlalchemy import select
from sqlalchemy.orm import InstrumentedAttribute

from app.models.chat import ChatConversation
from app.models.chat import ChatMessage
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.tag import FileTag
from app.models.tag import Tag
from app.models.user import User
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.files.file_availability import available_pred
from app.services.files.file_availability import unavailable_pred

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_F = MediaFile
_P = SpeakerProfile
_R = VoiceprintConsentRecord


def _owned(
    stmt: Select,
    owner_cols: tuple[
        InstrumentedAttribute[int], InstrumentedAttribute[int | None], InstrumentedAttribute[int]
    ],
    user_id: int,
    organization_id: int | None,
    after_id: int | None,
) -> Select:
    """Keep only the caller's rows, after the keyset cursor.

    ``owner_cols`` is the model's ``(user_id, organization_id, id)`` columns.
    """
    user_col, org_col, id_col = owner_cols
    stmt = stmt.where(user_col == user_id)
    if organization_id is not None:
        stmt = stmt.where(org_col == organization_id)
    if after_id is not None:
        stmt = stmt.where(id_col > after_id)
    return stmt


def file_page(
    db: Session, user_id: int, organization_id: int | None, after_id: int | None, limit: int
) -> list[MediaFile]:
    """A page of the person's available files, oldest id first (``ix_media_file_user_*``/pkey)."""
    stmt = _owned(
        select(_F).where(available_pred()),
        (_F.user_id, _F.organization_id, _F.id),
        user_id,
        organization_id,
        after_id,
    )
    return list(db.execute(stmt.order_by(_F.id).limit(limit)).scalars())


def unavailable_file_page(
    db: Session, user_id: int, organization_id: int | None, after_id: int | None, limit: int
) -> list[tuple[int, str]]:
    """``(id, uuid)`` of the person's trashed or quarantined files, for the exclusion list."""
    stmt = _owned(
        select(_F.id, _F.uuid).where(unavailable_pred()),
        (_F.user_id, _F.organization_id, _F.id),
        user_id,
        organization_id,
        after_id,
    )
    return [(int(i), str(u)) for i, u in db.execute(stmt.order_by(_F.id).limit(limit)).all()]


def tags_by_file(db: Session, file_ids: Sequence[int]) -> dict[int, list[tuple[str, str | None]]]:
    """``{file id: [(tag name, source)]}`` for a page of files (``file_tag`` index on the file)."""
    out: dict[int, list[tuple[str, str | None]]] = defaultdict(list)
    if not file_ids:
        return out
    rows = db.execute(
        select(FileTag.media_file_id, Tag.name, FileTag.source)
        .join(Tag, Tag.id == FileTag.tag_id)
        .where(FileTag.media_file_id.in_(file_ids))
        .order_by(FileTag.id)
    ).all()
    for file_id, name, source in rows:
        out[int(file_id)].append((str(name), source))
    return out


def collections_by_file(
    db: Session, file_ids: Sequence[int], user_id: int
) -> dict[int, list[tuple[str, str]]]:
    """``{file id: [(collection uuid, name)]}``: only the person's OWN collections."""
    out: dict[int, list[tuple[str, str]]] = defaultdict(list)
    if not file_ids:
        return out
    rows = db.execute(
        select(CollectionMember.media_file_id, Collection.uuid, Collection.name)
        .join(Collection, Collection.id == CollectionMember.collection_id)
        .where(CollectionMember.media_file_id.in_(file_ids), Collection.user_id == user_id)
        .order_by(CollectionMember.id)
    ).all()
    for file_id, uuid, name in rows:
        out[int(file_id)].append((str(uuid), str(name)))
    return out


def profile_page(
    db: Session, user_id: int, organization_id: int | None, after_id: int | None, limit: int
) -> list[SpeakerProfile]:
    """A page of the person's speaker profiles, oldest id first."""
    stmt = _owned(
        select(_P), (_P.user_id, _P.organization_id, _P.id), user_id, organization_id, after_id
    )
    return list(db.execute(stmt.order_by(_P.id).limit(limit)).scalars())


def occurrences_by_profile(
    db: Session, profile_ids: Sequence[int], user_id: int
) -> dict[int, list[tuple[Speaker, str]]]:
    """``{profile id: [(speaker, file uuid)]}`` over the person's own available files."""
    out: dict[int, list[tuple[Speaker, str]]] = defaultdict(list)
    if not profile_ids:
        return out
    rows = db.execute(
        select(Speaker, _F.uuid)
        .join(_F, _F.id == Speaker.media_file_id)
        .where(Speaker.profile_id.in_(profile_ids), _F.user_id == user_id, available_pred())
        .order_by(Speaker.id)
    ).all()
    for speaker, file_uuid in rows:
        out[int(speaker.profile_id)].append((speaker, str(file_uuid)))
    return out


def consent_record_page(
    db: Session, user_id: int, organization_id: int | None, after_id: int | None, limit: int
) -> list[VoiceprintConsentRecord]:
    """A page of the consent records about the person's files and profiles, oldest first."""
    mine = _R.media_file_id.in_(
        select(_F.id).where(_F.user_id == user_id)
    ) | _R.speaker_profile_id.in_(select(_P.id).where(_P.user_id == user_id))
    stmt = select(_R).where(mine)
    if organization_id is not None:
        stmt = stmt.where(_R.organization_id == organization_id)
    if after_id is not None:
        stmt = stmt.where(_R.id > after_id)
    return list(db.execute(stmt.order_by(_R.id).limit(limit)).scalars())


def profile_consent_record_page(
    db: Session, profile_id: int, after_id: int | None, limit: int
) -> list[VoiceprintConsentRecord]:
    """A page of one profile's consent records, oldest first (``ix_vcr_profile_recorded``)."""
    stmt = select(_R).where(_R.speaker_profile_id == profile_id)
    if after_id is not None:
        stmt = stmt.where(_R.id > after_id)
    return list(db.execute(stmt.order_by(_R.id).limit(limit)).scalars())


def conversation_page(
    db: Session, user_id: int, organization_id: int | None, after_id: int | None, limit: int
) -> list[ChatConversation]:
    """A page of the person's chat conversations, oldest id first."""
    c = ChatConversation
    stmt = _owned(
        select(c), (c.user_id, c.organization_id, c.id), user_id, organization_id, after_id
    )
    return list(db.execute(stmt.order_by(c.id).limit(limit)).scalars())


def messages_by_conversation(
    db: Session, conversation_ids: Sequence[int]
) -> dict[int, list[ChatMessage]]:
    """``{conversation id: messages in order}`` for a page of conversations."""
    out: dict[int, list[ChatMessage]] = defaultdict(list)
    if not conversation_ids:
        return out
    rows = db.execute(
        select(ChatMessage)
        .where(ChatMessage.conversation_id.in_(conversation_ids))
        .order_by(ChatMessage.conversation_id, ChatMessage.id)
    ).scalars()
    for message in rows:
        out[int(message.conversation_id)].append(message)
    return out


def organization_uuid(db: Session, organization_id: int) -> str | None:
    """The public uuid of an organization (primary key), for the manifest."""
    value = db.execute(select(Organization.uuid).where(Organization.id == organization_id)).scalar()
    return str(value) if value is not None else None


def profile_by_id(db: Session, profile_id: int) -> SpeakerProfile | None:
    """A speaker profile by primary key, or None."""
    return db.execute(select(_P).where(_P.id == profile_id)).scalar_one_or_none()


def user_by_uuid(db: Session, user_uuid: uuid_pkg.UUID) -> User | None:
    """A user by public uuid (unique index), or None."""
    return db.execute(select(User).where(User.uuid == user_uuid)).scalar_one_or_none()


def member_by_uuid(db: Session, user_uuid: uuid_pkg.UUID, organization_id: int) -> User | None:
    """The user with this uuid when they are a member of the organization, else None.

    An unknown uuid and a non-member answer the same, so it is no way to probe membership.
    """
    return db.execute(
        select(User)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .where(User.uuid == user_uuid, OrganizationMembership.organization_id == organization_id)
    ).scalar_one_or_none()


def owned_profile(db: Session, profile_uuid: uuid_pkg.UUID, user_id: int) -> SpeakerProfile | None:
    """The speaker profile with this uuid when ``user_id`` owns it, else None."""
    return db.execute(
        select(_P).where(_P.uuid == profile_uuid, _P.user_id == user_id)
    ).scalar_one_or_none()


def profile_uuids(db: Session, profile_ids: Sequence[int]) -> dict[int, uuid_pkg.UUID]:
    """``{profile id: uuid}`` for the profiles a page of exports names (one query)."""
    if not profile_ids:
        return {}
    return {
        int(i): u for i, u in db.execute(select(_P.id, _P.uuid).where(_P.id.in_(list(profile_ids))))
    }
