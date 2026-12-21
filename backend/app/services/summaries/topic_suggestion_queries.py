"""Reads and batch bookkeeping behind the topic-suggestion endpoints.

Functions take a ``Session`` and plain arguments and never commit; the caller owns the
transaction.
"""

import uuid as uuid_pkg
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.task import Task
from app.models.topic import TopicSuggestion
from app.models.upload_batch import UploadBatch


def suggestion_for_file(db: Session, media_file_id: int) -> TopicSuggestion | None:
    """The stored AI suggestion row for a file, if one exists."""
    return db.query(TopicSuggestion).filter(TopicSuggestion.media_file_id == media_file_id).first()


def reopen_suggestion(
    db: Session,
    suggestion_id: int,
    *,
    suggested_tags: list[dict[str, Any]],
    suggested_collections: list[dict[str, Any]],
) -> None:
    """Replace a stored suggestion's content and offer it for review again (``pending``).

    The one status transition a stored suggestion makes after it is created: a regenerated
    suggestion goes back to ``pending`` whatever the user did with the previous one. One
    ``UPDATE``; a loaded instance in the session is updated with it.
    """
    db.query(TopicSuggestion).filter(TopicSuggestion.id == suggestion_id).update(
        {
            TopicSuggestion.suggested_tags: suggested_tags,
            TopicSuggestion.suggested_collections: suggested_collections,
            TopicSuggestion.status: "pending",
        },
        synchronize_session="evaluate",
    )


def topic_extraction_in_flight(db: Session, file_id: int, since: datetime) -> bool:
    """Whether a topic-extraction task of the file is pending or running and was created at or after ``since``."""
    row = (
        db.query(Task.id)
        .filter(
            Task.media_file_id == file_id,
            Task.task_type == "topic_extraction",
            Task.status.in_(("pending", "in_progress")),
            Task.created_at >= since,
        )
        .first()
    )
    return row is not None


def link_files_to_new_batch(
    db: Session, file_uuids: Sequence[str], user_id: int
) -> UploadBatch | None:
    """Group ``file_uuids`` under one new ``UploadBatch`` unless they already share exactly one.

    Downstream batch grouping in the extraction task keys on ``upload_batch_id``. Flushes the
    new batch and the file updates but does not commit. Returns the new batch, or None when
    the files already share a single batch.
    """
    files = db.query(MediaFile).filter(MediaFile.uuid.in_(file_uuids)).all()
    batch_ids = {mf.upload_batch_id for mf in files if mf.upload_batch_id}
    if len(batch_ids) == 1:
        return None
    batch = UploadBatch(
        uuid=uuid_pkg.uuid4(),
        user_id=user_id,
        source="batch_extract",
        file_count=len(files),
    )
    db.add(batch)
    db.flush()
    for mf in files:
        mf.upload_batch_id = batch.id
    return batch
