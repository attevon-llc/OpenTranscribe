"""The statements of the summary and topic tasks: the repository layer.

Every function takes the task's ``Session`` first and none commits. The status writes are
single-row UPDATEs by primary key; the transcript read is one statement with the speakers joined,
so the prompt builders run no query per segment.
"""

from __future__ import annotations

from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session
from sqlalchemy.orm import joinedload

from app.models.media import MediaFile
from app.models.prompt import UserSetting
from app.models.topic import TopicSuggestion
from app.models.transcript_segment import TranscriptSegment
from app.models.upload_batch import UploadBatch
from app.services.access.tenant_sharing import owner_shares_tenant_with


def shared_context_still_shared(db: Session, shared_from_id: int, user_id: int) -> bool:
    """Whether ``shared_from_id`` still shares its organization context with ``user_id``.

    Both must be in one tenant (the stored pointer outlives membership changes).
    """
    return bool(
        db.execute(
            select(
                exists().where(
                    UserSetting.user_id == shared_from_id,
                    UserSetting.setting_key == "org_context_is_shared",
                    UserSetting.setting_value == "true",
                    owner_shares_tenant_with(UserSetting.user_id, user_id),
                )
            )
        ).scalar()
    )


def segments_with_speakers(db: Session, file_id: int) -> list[TranscriptSegment]:
    """The file's segments in time order with each speaker loaded in the same statement."""
    return list(
        db.execute(
            select(TranscriptSegment)
            .options(joinedload(TranscriptSegment.speaker))
            .where(TranscriptSegment.media_file_id == file_id)
            .order_by(
                TranscriptSegment.start_time, TranscriptSegment.end_time, TranscriptSegment.id
            )
        )
        .scalars()
        .unique()
        .all()
    )


def set_summary_not_configured(db: Session, file_id: int) -> None:
    """Mark the file's summary as not configured and drop its data. Not committed."""
    db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id)
        .values(summary_status="not_configured", summary_data=None)
        .execution_options(synchronize_session=False)
    )


def set_summary_failed(db: Session, file_id: int) -> None:
    """Mark the file's summary as failed. Not committed."""
    db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id)
        .values(summary_status="failed")
        .execution_options(synchronize_session=False)
    )


def get_upload_batch(db: Session, batch_id: int) -> UploadBatch | None:
    """The upload batch row, or ``None``."""
    return db.execute(select(UploadBatch).where(UploadBatch.id == batch_id)).scalars().first()


def batch_file_ids(db: Session, batch_id: int) -> list[int]:
    """Ids of the files that belong to the upload batch."""
    return [
        int(row[0])
        for row in db.execute(select(MediaFile.id).where(MediaFile.upload_batch_id == batch_id))
    ]


def suggestion_count(db: Session, file_ids: list[int]) -> int:
    """How many topic suggestions the given files have."""
    return int(
        db.execute(
            select(func.count())
            .select_from(TopicSuggestion)
            .where(TopicSuggestion.media_file_id.in_(file_ids))
        ).scalar_one()
    )


def claim_batch_grouping(db: Session, batch_id: int) -> bool:
    """Compare-and-swap ``pending`` to ``processing``: ``True`` for the one caller that won.

    Not committed; the caller commits before it dispatches.
    """
    result = db.execute(
        update(UploadBatch)
        .where(UploadBatch.id == batch_id, UploadBatch.grouping_status == "pending")
        .values(grouping_status="processing")
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0
