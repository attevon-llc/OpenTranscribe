"""SQL of the GDPR Art. 17 erasure (#442, #1353).

The repository layer of :mod:`app.services.privacy.gdpr_erasure_service` and
:mod:`app.services.privacy.gdpr_erasure_steps`. Every function takes the session first and never
commits: the erasure commits where its three-phase session rule says so. A scope function
(``profiles_scope``, ``comments_scope``) returns an unexecuted ``Query`` the steps filter and
delete through this module, so a held file's rows are never deleted. Plans:
``tests/unit/privacy/test_gdpr_erasure_plans.py``.

A fixed handful of tables is read by one function with one statement each (``member_owned_rows``,
``user_owned_rows``), never by a loop around the session.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import func
from sqlalchemy.orm import Query
from sqlalchemy.orm import Session

from app.models.chat import ChatConversation
from app.models.collection import Collection
from app.models.comment import Comment
from app.models.content_hold import ContentHold
from app.models.custom_vocabulary import CustomVocabulary
from app.models.erasure import ErasureLedgerEntry
from app.models.hidden_media import UserHiddenMedia
from app.models.legal_acceptance import LegalAcceptance
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.prompt import SummaryPrompt
from app.models.prompt import UserSetting
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerProfile
from app.models.tag import Tag
from app.models.task import Task
from app.models.user import User
from app.models.watch_source import WatchSource
from app.services.erasure_receipt.capture_queries import profile_keeps_held_voice
from app.services.privacy.erasure_org_member_queries import owned_since


def count_legal_acceptances(db: Session, user_id: int) -> int:
    """Acceptance rows the user delete will pseudonymise rather than remove (v451)."""
    return int(
        db.query(func.count(LegalAcceptance.id)).filter(LegalAcceptance.user_id == user_id).scalar()
        or 0
    )


def user_by_id(db: Session, user_id: int) -> User | None:
    """The user row, or None."""
    return db.query(User).filter(User.id == user_id).first()


def organization_by_id(db: Session, organization_id: int) -> Organization | None:
    """The organization row, or None."""
    return db.query(Organization).filter(Organization.id == organization_id).first()


def file_by_uuid(db: Session, file_uuid: Any) -> MediaFile | None:
    """The media file with this uuid, or None."""
    return db.query(MediaFile).filter(MediaFile.uuid == file_uuid).first()


def ledger_entry_by_id(db: Session, entry_id: int) -> ErasureLedgerEntry | None:
    """The entry re-read after a rollback expired the session's instance of it."""
    return db.query(ErasureLedgerEntry).filter(ErasureLedgerEntry.id == entry_id).first()


def files_of_user(db: Session, user_id: int) -> list[MediaFile]:
    """Every file the user owns."""
    return db.query(MediaFile).filter(MediaFile.user_id == user_id).all()


def files_of_organization(db: Session, organization_id: int) -> list[MediaFile]:
    """Every file stamped with the organization."""
    return db.query(MediaFile).filter(MediaFile.organization_id == organization_id).all()


def member_files(
    db: Session, user_id: int, organization_id: int, created_before: datetime | None
) -> list[MediaFile]:
    """The member's files in the organization, those they got at or before ``created_before``."""
    query = db.query(MediaFile).filter(
        MediaFile.user_id == user_id, MediaFile.organization_id == organization_id
    )
    if created_before is not None:
        query = query.filter(owned_since(MediaFile, "upload_time") <= created_before)
    return query.all()


def profiles_scope(
    db: Session,
    *,
    user_id: int | None = None,
    organization_id: int | None = None,
    created_before: datetime | None = None,
) -> Query[SpeakerProfile]:
    """The speaker profiles of an owner (``user_id``), a tenant (``organization_id``) or both."""
    query = db.query(SpeakerProfile)
    if user_id is not None:
        query = query.filter(SpeakerProfile.user_id == user_id)
    if organization_id is not None:
        query = query.filter(SpeakerProfile.organization_id == organization_id)
    if created_before is not None:
        query = query.filter(owned_since(SpeakerProfile, "created_at") <= created_before)
    return query


def split_by_held_voice(profiles: Query[SpeakerProfile]) -> tuple[int, list[SpeakerProfile]]:
    """``(how many are linked to a speaker of a held file, the rest)`` of a profile scope."""
    kept = int(profiles.filter(profile_keeps_held_voice()).count())
    return kept, list(profiles.filter(~profile_keeps_held_voice()).all())


def deattribute_user_org_collections(db: Session, user_id: int) -> None:
    """Organization collections are the tenant's: the user's lose the user, personal ones stay."""
    db.query(Collection).filter(
        Collection.user_id == user_id, Collection.organization_id.is_not(None)
    ).update({Collection.user_id: None}, synchronize_session=False)


def deattribute_member_collections(
    db: Session, user_id: int, organization_id: int, created_before: datetime | None
) -> None:
    """The member's collections in the organization are the tenant's: they lose the member."""
    query = db.query(Collection).filter(
        Collection.user_id == user_id, Collection.organization_id == organization_id
    )
    if created_before is not None:
        query = query.filter(owned_since(Collection, "created_at") <= created_before)
    query.update({Collection.user_id: None}, synchronize_session=False)


def deattribute_member_tags(
    db: Session, user_id: int, organization_id: int, created_before: datetime | None
) -> None:
    """The member's organization tags are the tenant's vocabulary: they stay, un-named."""
    query = db.query(Tag).filter(Tag.user_id == user_id, Tag.organization_id == organization_id)
    if created_before is not None:
        query = query.filter(owned_since(Tag, "created_at") <= created_before)
    query.update({Tag.user_id: None}, synchronize_session=False)


def user_owned_rows(db: Session, user_id: int) -> tuple[list[Any], list[Any], list[Any]]:
    """``(speaker collections, collections, chat conversations)`` the user owns."""
    return (
        _owned(db, SpeakerCollection, user_id),
        _owned(db, Collection, user_id),
        _owned(db, ChatConversation, user_id),
    )


def _owned(db: Session, model: Any, user_id: int) -> list[Any]:
    return list(db.query(model).filter(model.user_id == user_id).all())


def member_owned_rows(
    db: Session, user_id: int, organization_id: int, created_before: datetime | None
) -> tuple[list[Any], ...]:
    """The member's rows stamped with the organization, one statement per table.

    The order is speaker collections, chat conversations, prompts, settings, vocabularies, watch
    sources.
    """
    return (
        _member_rows(db, SpeakerCollection, user_id, organization_id, created_before),
        _member_rows(db, ChatConversation, user_id, organization_id, created_before),
        _member_rows(db, SummaryPrompt, user_id, organization_id, created_before),
        _member_rows(db, UserSetting, user_id, organization_id, created_before),
        _member_rows(db, CustomVocabulary, user_id, organization_id, created_before),
        _member_rows(db, WatchSource, user_id, organization_id, created_before),
    )


def _member_rows(
    db: Session, model: Any, user_id: int, organization_id: int, created_before: datetime | None
) -> list[Any]:
    query = db.query(model).filter(
        model.user_id == user_id, model.organization_id == organization_id
    )
    if created_before is not None:
        query = query.filter(owned_since(model, "created_at") <= created_before)
    return list(query.all())


def _organization_file_ids(db: Session, organization_id: int) -> Any:
    """The organization's files as a subquery: the tenant of a comment or task is its file's."""
    return (
        db.query(MediaFile.id)
        .filter(MediaFile.organization_id == organization_id)
        .scalar_subquery()
    )


def comments_scope(
    db: Session,
    user_id: int,
    *,
    organization_id: int | None = None,
    created_before: datetime | None = None,
) -> Query[Comment]:
    """The user's comments, on the files of one organization when ``organization_id`` is given.

    Neither table has an organization of its own: the tenant is the file's.
    """
    query = db.query(Comment).filter(Comment.user_id == user_id)
    if organization_id is not None:
        query = query.filter(Comment.media_file_id.in_(_organization_file_ids(db, organization_id)))
    if created_before is not None:
        query = query.filter(Comment.created_at <= created_before)
    return query


def held_comment_file_uuids(
    db: Session, comments: Query[Comment], held: ColumnElement[bool]
) -> list[str]:
    """The uuids of the files that ``comments`` sit on and ``held`` selects.

    ``held`` is the hold guard's predicate, passed in by the erasure step so its call to the guard
    stays where a reader looks.
    """
    return [
        str(row[0])
        for row in db.query(MediaFile.uuid)
        .filter(
            held,
            MediaFile.id.in_(comments.with_entities(Comment.media_file_id).scalar_subquery()),
        )
        .distinct()
    ]


def delete_comments_on_files(comments: Query[Comment], file_ids: Any) -> int:
    """Delete the comments of ``comments`` that sit on ``file_ids``.

    ``file_ids`` is the hold guard's ``unheld_file_ids()``, passed in by the erasure step.
    """
    deletable = comments.filter(Comment.media_file_id.in_(file_ids))
    return int(deletable.delete(synchronize_session=False))


def delete_user_tasks(db: Session, user_id: int) -> int:
    """Delete every task the user created; returns the row count."""
    return db.query(Task).filter(Task.user_id == user_id).delete(synchronize_session=False)


def delete_user_hidden_media(db: Session, user_id: int) -> int:
    """Delete the user's per-user hide rows (v465); returns the row count."""
    return (
        db.query(UserHiddenMedia)
        .filter(UserHiddenMedia.user_id == user_id)
        .delete(synchronize_session=False)
    )


def delete_member_tasks(
    db: Session, user_id: int, organization_id: int, created_before: datetime | None
) -> int:
    """Delete the member's tasks on the organization's files, at or before ``created_before`` when given."""
    query = db.query(Task).filter(
        Task.user_id == user_id, Task.media_file_id.in_(_organization_file_ids(db, organization_id))
    )
    if created_before is not None:
        query = query.filter(owned_since(Task, "created_at") <= created_before)
    return query.delete(synchronize_session=False)


def delete_member_hidden_media(
    db: Session, user_id: int, organization_id: int, created_before: datetime | None
) -> int:
    """The member's hide rows on the tenant's files (v465)."""
    query = db.query(UserHiddenMedia).filter(
        UserHiddenMedia.user_id == user_id,
        UserHiddenMedia.media_file_id.in_(_organization_file_ids(db, organization_id)),
    )
    if created_before is not None:
        query = query.filter(UserHiddenMedia.hidden_at <= created_before)
    return query.delete(synchronize_session=False)


def organization_speaker_collections(db: Session, organization_id: int) -> list[SpeakerCollection]:
    """The organization's speaker collections."""
    return (
        db.query(SpeakerCollection)
        .filter(SpeakerCollection.organization_id == organization_id)
        .all()
    )


def organization_collections(db: Session, organization_id: int) -> list[Collection]:
    """The organization's collections."""
    return db.query(Collection).filter(Collection.organization_id == organization_id).all()


def delete_organization_tags(db: Session, organization_id: int) -> int:
    """The tag vocabulary of the organization (v420); ``file_tag`` and ``tag_share`` CASCADE."""
    return (
        db.query(Tag)
        .filter(Tag.organization_id == organization_id)
        .delete(synchronize_session=False)
    )


def count_memberships(db: Session, organization_id: int) -> int:
    """How many membership rows the organization has."""
    return (
        db.query(OrganizationMembership)
        .filter(OrganizationMembership.organization_id == organization_id)
        .count()
    )


def count_active_holds(db: Session, organization_id: int) -> int:
    """Active organization legal holds (#1276)."""
    return (
        db.query(ContentHold)
        .filter(ContentHold.organization_id == organization_id, ContentHold.released_at.is_(None))
        .count()
    )
