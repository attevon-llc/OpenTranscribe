"""The statements behind auto-labelling (``auto_label_service``). Nothing here commits."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.models.collection import Collection as CollectionModel
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.models.topic import TopicSuggestion
from app.models.upload_batch import UploadBatch
from app.services.access.permission_service import PermissionService


def tenant_collection_names(
    db: Session, user_id: int, organization_id: int | None
) -> list[tuple[int, str]]:
    """``(id, name)`` of every collection in the tenant, whether or not the user may use it."""
    rows = (
        db.query(CollectionModel.id, CollectionModel.name)
        .filter(PermissionService.collection_tenant_pred(user_id, organization_id))
        .all()
    )
    return [(int(row[0]), row[1]) for row in rows]


def collection_member(db: Session, collection_id: int, file_id: int) -> CollectionMember | None:
    """The membership of the file in the collection, or None."""
    return (
        db.query(CollectionMember)
        .filter(
            CollectionMember.collection_id == collection_id,
            CollectionMember.media_file_id == file_id,
        )
        .first()
    )


def upload_batch(db: Session, batch_id: int) -> UploadBatch | None:
    """The upload batch, or None."""
    return db.query(UploadBatch).filter(UploadBatch.id == batch_id).first()


def batch_files(db: Session, batch_id: int) -> list[MediaFile]:
    """Every file of the upload batch."""
    return db.query(MediaFile).filter(MediaFile.upload_batch_id == batch_id).all()


def suggestions_for_files(db: Session, file_ids: Collection[int]) -> list[TopicSuggestion]:
    """The topic suggestions of these files."""
    if not file_ids:
        return []
    return db.query(TopicSuggestion).filter(TopicSuggestion.media_file_id.in_(list(file_ids))).all()
