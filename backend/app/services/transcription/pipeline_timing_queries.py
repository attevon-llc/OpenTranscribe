"""Persisted pipeline-timing queries: the admin timing routes' reads and the stage records.

None of these commit; the caller's session scope does.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import Row
from sqlalchemy import func
from sqlalchemy import insert
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.db.keyset import Keyset
from app.db.keyset import after
from app.db.keyset import split_page
from app.models.media import MediaFile
from app.models.pipeline_stage_record import PipelineStageRecord
from app.models.pipeline_timing import FilePipelineTiming
from app.models.user import User


def get_timing_by_task_id(db: Session, task_id: str) -> FilePipelineTiming | None:
    """The persisted timing row for a Celery task, or ``None``."""
    return db.query(FilePipelineTiming).filter(FilePipelineTiming.task_id == task_id).first()


#: Newest first; ``task_id`` makes the order total, so rows tied on ``created_at`` neither repeat
#: nor vanish between pages.
TIMING_KEYSET = Keyset(
    [FilePipelineTiming.created_at, FilePipelineTiming.task_id], ["desc", "desc"]
)


def list_recent_timing_rows(
    db: Session, limit: int, user_id: int | None = None, cursor: str | None = None
) -> list[FilePipelineTiming]:
    """The newest ``limit`` timing rows first, optionally one owner's, after ``cursor``."""
    stmt = select(FilePipelineTiming).order_by(*TIMING_KEYSET.order_by()).limit(limit)
    if user_id is not None:
        stmt = stmt.where(FilePipelineTiming.user_id == user_id)
    stmt = after(stmt, TIMING_KEYSET, TIMING_KEYSET.parse(cursor))
    return list(db.execute(stmt).scalars().all())


def list_timing_page(
    db: Session, limit: int, cursor: str | None, user_id: int | None = None
) -> tuple[list[FilePipelineTiming], str | None]:
    """One keyset page and the cursor of the next (``None`` on the last).

    Raises :class:`~app.db.keyset.InvalidCursorError` for a cursor this sort did not make.
    """
    rows = list_recent_timing_rows(db, limit + 1, user_id, cursor)
    return split_page(rows, limit, TIMING_KEYSET)


def timing_public_ids(
    db: Session, rows: list[FilePipelineTiming]
) -> tuple[dict[int, str], dict[int, str]]:
    """``({file id: uuid}, {user id: uuid})`` for the rows, two primary-key reads.

    The timing table keys its file and owner by integer; the routes name them by uuid.
    """
    file_ids = {r.file_id for r in rows}
    user_ids = {r.user_id for r in rows if r.user_id is not None}
    files = (
        {
            int(i): str(u)
            for i, u in db.execute(
                select(MediaFile.id, MediaFile.uuid).where(MediaFile.id.in_(file_ids))
            )
        }
        if file_ids
        else {}
    )
    users = (
        {
            int(i): str(u)
            for i, u in db.execute(select(User.id, User.uuid).where(User.id.in_(user_ids)))
        }
        if user_ids
        else {}
    )
    return files, users


def insert_stage_records(db: Session, rows: list[dict[str, Any]]) -> None:
    """Insert every row in ONE statement.

    ``rows`` carry the columns of ``PipelineStageRecord`` except ``id`` and ``uuid``, which are
    assigned here (the public key is never client input).
    """
    if rows:
        db.execute(
            insert(PipelineStageRecord).values([{**r, "uuid": uuid_pkg.uuid4()} for r in rows])
        )


def file_audio_seconds(db: Session, file_id: int) -> float | None:
    """The file's duration in seconds, or ``None`` when it has none or is gone."""
    return db.execute(
        select(MediaFile.duration).where(MediaFile.id == file_id)
    ).scalar_one_or_none()


def stage_waterfall_page(
    db: Session,
    file_id: int,
    *,
    after: tuple[datetime, int] | None,
    limit: int,
) -> list[Row[Any]]:
    """One file's stage records in ``(started_at, id)`` order, strictly after the cursor.

    The cursor is the ``(started_at, id)`` of the last row of the previous page. ``rtf`` is the
    realtime factor, ``audio_seconds / (duration_ms / 1000)``: ``NULL`` when the record has no
    audio seconds or took no measurable time.
    """
    rtf = (
        PipelineStageRecord.audio_seconds / func.nullif(PipelineStageRecord.duration_ms / 1000.0, 0)
    ).label("rtf")
    stmt = (
        select(PipelineStageRecord, rtf)
        .where(PipelineStageRecord.file_id == file_id)
        .order_by(PipelineStageRecord.started_at, PipelineStageRecord.id)
        .limit(limit)
    )
    if after is not None:
        stmt = stmt.where(
            tuple_(PipelineStageRecord.started_at, PipelineStageRecord.id)
            > tuple_(literal(after[0]), literal(after[1]))
        )
    return list(db.execute(stmt).all())


def stage_record_position(
    db: Session, file_id: int, record_uuid: uuid_pkg.UUID
) -> tuple[datetime, int] | None:
    """The ``(started_at, id)`` of the file's record named ``record_uuid``, or ``None``.

    ``None`` means the record is not this file's, so another file's uuid never positions a page.
    """
    row = db.execute(
        select(PipelineStageRecord.started_at, PipelineStageRecord.id).where(
            PipelineStageRecord.file_id == file_id, PipelineStageRecord.uuid == record_uuid
        )
    ).one_or_none()
    return (row[0], row[1]) if row else None


def upsert_pipeline_timing(db: Session, payload: dict[str, Any]) -> None:
    """Insert the timing row, merging into the one for the same ``task_id`` (ON CONFLICT).

    ``payload`` carries ``task_id``, ``file_id`` and the parsed marker columns; every column but
    the identity ones is overwritten on a repeat, so a retry or an error-path flush merges.
    """
    stmt = pg_insert(FilePipelineTiming).values(**payload)
    update_cols = {
        c: stmt.excluded[c] for c in payload if c not in ("task_id", "file_id", "user_id")
    }
    if update_cols:
        stmt = stmt.on_conflict_do_update(index_elements=["task_id"], set_=update_cols)
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=["task_id"])
    db.execute(stmt)
