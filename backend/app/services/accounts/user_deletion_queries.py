"""The statements of an account deletion: the bulk deletes and the reads that scope them.

Every function takes the request's ``Session`` first and none commits: ``user_deletion_service``
keeps the savepoint and the transaction. The bulk deletes use ``synchronize_session=False`` on
purpose (they never load instances; see ``user_deletion_service._delete_user_media_files``).
"""

from __future__ import annotations

from collections.abc import Collection as Ids
from collections.abc import Sequence
from typing import Any

from sqlalchemy import exists
from sqlalchemy.orm import Session

from app.models.analytics import Analytics
from app.models.collection import Collection
from app.models.collection import CollectionMember
from app.models.comment import Comment
from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.models.prompt import SummaryPrompt
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerCollectionMember
from app.models.speaker import SpeakerProfile
from app.models.tag import FileTag
from app.models.task import Task as TaskModel
from app.models.transcript_segment import TranscriptSegment


def speaker_ids_and_uuids(db: Session, user_id: int) -> list[Any]:
    """``(id, uuid)`` of every speaker the account owns."""
    return db.query(Speaker.id, Speaker.uuid).filter(Speaker.user_id == user_id).all()


def detach_segments_from_speakers(db: Session, speaker_ids: Sequence[int]) -> int:
    """Null ``speaker_id`` on every segment pointing at one of ``speaker_ids``; rows touched."""
    return (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.speaker_id.in_(speaker_ids))
        .update({TranscriptSegment.speaker_id: None}, synchronize_session=False)
    )


def delete_speakers_of_user(db: Session, user_id: int) -> int:
    """Delete the account's speakers; rows deleted."""
    return db.query(Speaker).filter(Speaker.user_id == user_id).delete(synchronize_session=False)


def speaker_collection_ids(db: Session, user_id: int) -> list[int]:
    """Ids of the account's speaker collections."""
    return [
        row[0]
        for row in db.query(SpeakerCollection.id).filter(SpeakerCollection.user_id == user_id)
    ]


def delete_speaker_collection_members(db: Session, collection_ids: Sequence[int]) -> int:
    """Delete the members of the given speaker collections; rows deleted."""
    return (
        db.query(SpeakerCollectionMember)
        .filter(SpeakerCollectionMember.collection_id.in_(collection_ids))
        .delete(synchronize_session=False)
    )


def delete_speaker_collections_of_user(db: Session, user_id: int) -> int:
    """Delete the account's speaker collections; rows deleted."""
    return (
        db.query(SpeakerCollection)
        .filter(SpeakerCollection.user_id == user_id)
        .delete(synchronize_session=False)
    )


def deattribute_org_collections(db: Session, user_id: int) -> int:
    """Set ``user_id`` NULL on the account's ORGANIZATION collections (they belong to the tenant)."""
    return (
        db.query(Collection)
        .filter(Collection.user_id == user_id, Collection.organization_id.is_not(None))
        .update({Collection.user_id: None}, synchronize_session=False)
    )


def personal_collection_ids(db: Session, user_id: int) -> list[int]:
    """Ids of the collections still attributed to the account (the personal ones)."""
    return [row[0] for row in db.query(Collection.id).filter(Collection.user_id == user_id)]


def delete_collection_members(db: Session, collection_ids: Sequence[int]) -> int:
    """Delete the members of the given collections; rows deleted."""
    return (
        db.query(CollectionMember)
        .filter(CollectionMember.collection_id.in_(collection_ids))
        .delete(synchronize_session=False)
    )


def delete_collections_of_user(db: Session, user_id: int) -> int:
    """Delete the collections still attributed to the account; rows deleted."""
    return (
        db.query(Collection).filter(Collection.user_id == user_id).delete(synchronize_session=False)
    )


def delete_speaker_profiles_of_user(db: Session, user_id: int) -> int:
    """Delete the account's speaker profiles; rows deleted."""
    return (
        db.query(SpeakerProfile)
        .filter(SpeakerProfile.user_id == user_id)
        .delete(synchronize_session=False)
    )


def delete_comments_of_user(db: Session, user_id: int) -> int:
    """Delete the comments the account wrote; rows deleted."""
    return db.query(Comment).filter(Comment.user_id == user_id).delete(synchronize_session=False)


def delete_tasks_of_user(db: Session, user_id: int) -> int:
    """Delete the background-task rows the account owns; rows deleted."""
    return (
        db.query(TaskModel).filter(TaskModel.user_id == user_id).delete(synchronize_session=False)
    )


def delete_summary_prompts_of_user(db: Session, user_id: int) -> int:
    """Delete the account's summary prompts; rows deleted."""
    return (
        db.query(SummaryPrompt)
        .filter(SummaryPrompt.user_id == user_id)
        .delete(synchronize_session=False)
    )


def held_file_ids(db: Session, user_id: int) -> list[int]:
    """Ids of the account's files under a platform or organization legal hold."""
    from app.services.holds.hold_guard import held_pred

    return [
        int(row[0])
        for row in db.query(MediaFile.id).filter(MediaFile.user_id == user_id, held_pred())
    ]


def commented_held_file_ids(db: Session, user_id: int) -> list[int]:
    """Ids of held files owned by somebody else on which the account wrote a comment."""
    from app.services.holds.hold_guard import held_pred

    return [
        int(row[0])
        for row in db.query(MediaFile.id)
        .filter(
            MediaFile.user_id != user_id,
            held_pred(),
            exists().where(Comment.media_file_id == MediaFile.id, Comment.user_id == user_id),
        )
        .distinct()
    ]


def media_file_ids_of_user(db: Session, user_id: int) -> list[int]:
    """Ids of every media file the account owns."""
    return [row[0] for row in db.query(MediaFile.id).filter(MediaFile.user_id == user_id)]


def delete_segments_of_files(db: Session, media_ids: Sequence[int]) -> int:
    """Delete the transcript segments of the given files; rows deleted."""
    return (
        db.query(TranscriptSegment)
        .filter(TranscriptSegment.media_file_id.in_(media_ids))
        .delete(synchronize_session=False)
    )


def delete_file_tags_of_files(db: Session, media_ids: Sequence[int]) -> int:
    """Delete the tag links of the given files; rows deleted."""
    return (
        db.query(FileTag)
        .filter(FileTag.media_file_id.in_(media_ids))
        .delete(synchronize_session=False)
    )


def delete_analytics_of_files(db: Session, media_ids: Sequence[int]) -> int:
    """Delete the analytics rows of the given files; rows deleted."""
    return (
        db.query(Analytics)
        .filter(Analytics.media_file_id.in_(media_ids))
        .delete(synchronize_session=False)
    )


def delete_comments_on_files(db: Session, media_ids: Sequence[int]) -> int:
    """Delete every comment on the given files, whoever wrote it; rows deleted."""
    return (
        db.query(Comment)
        .filter(Comment.media_file_id.in_(media_ids))
        .delete(synchronize_session=False)
    )


def delete_tasks_on_files(db: Session, media_ids: Sequence[int]) -> int:
    """Delete every task row against the given files, whoever owns it; rows deleted."""
    return (
        db.query(TaskModel)
        .filter(TaskModel.media_file_id.in_(media_ids))
        .delete(synchronize_session=False)
    )


def file_uuids_of_ids(db: Session, media_ids: Ids[int]) -> list[str]:
    """Public UUIDs (as text) of the given media file ids."""
    return [str(row[0]) for row in db.query(MediaFile.uuid).filter(MediaFile.id.in_(media_ids))]


def delete_media_files_of_user(db: Session, user_id: int) -> int:
    """Bulk-delete the account's media files; rows deleted."""
    return (
        db.query(MediaFile).filter(MediaFile.user_id == user_id).delete(synchronize_session=False)
    )


def organization_ids_of_user(db: Session, user_id: int) -> list[int]:
    """Ids of the organizations the account is a member of."""
    return [
        int(row[0])
        for row in db.query(OrganizationMembership.organization_id).filter(
            OrganizationMembership.user_id == user_id
        )
    ]
