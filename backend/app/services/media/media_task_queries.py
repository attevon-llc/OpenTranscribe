"""The statements of the media tasks (waveform, thumbnails): the repository layer.

Every function takes the task's ``Session`` first and none commits; the task keeps the
transaction boundary it had. Reads project only the columns the task uses, so the ``waveform_data``
JSONB is never loaded by a listing. The thumbnail pages are keyset pages on ``media_file.id``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from typing import cast

from sqlalchemy import Row
from sqlalchemy import Table
from sqlalchemy import bindparam
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile


def waveform_target(db: Session, file_id: int) -> Row[Any] | None:
    """``(id, storage_path, filename)`` of one file, or ``None`` when the row is gone."""
    return db.execute(
        select(MediaFile.id, MediaFile.storage_path, MediaFile.filename).where(
            MediaFile.id == file_id
        )
    ).first()


def waveform_candidates(db: Session, *, file_id: int | None, skip_existing: bool) -> list[Row[Any]]:
    """``(id, storage_path, filename)`` of the completed audio and video files to draw.

    ``file_id`` narrows the run to one file; ``skip_existing`` drops the files that already
    carry a waveform.
    """
    stmt = (
        select(MediaFile.id, MediaFile.storage_path, MediaFile.filename)
        .where(MediaFile.status == FileStatus.COMPLETED)
        .where(MediaFile.content_type.like("audio/%") | MediaFile.content_type.like("video/%"))
        .order_by(MediaFile.id)
    )
    if file_id is not None:
        stmt = stmt.where(MediaFile.id == file_id)
    if skip_existing:
        stmt = stmt.where(MediaFile.waveform_data.is_(None))
    return list(db.execute(stmt).all())


def media_filename(db: Session, file_id: int) -> str | None:
    """The file's original name, or ``None`` when the row is gone."""
    name: str | None = db.execute(
        select(MediaFile.filename).where(MediaFile.id == file_id)
    ).scalar()
    return name


def audio_stream_index(db: Session, file_id: int) -> int | None:
    """The audio track the user chose for the file (``None`` = the first)."""
    index: int | None = db.execute(
        select(MediaFile.audio_stream_index).where(MediaFile.id == file_id)
    ).scalar()
    return index


def set_waveform_data(db: Session, file_id: int, waveform_data: dict[str, Any]) -> bool:
    """Store the drawn waveform; ``False`` when the file row is gone. Not committed."""
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id)
        .values(waveform_data=waveform_data)
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


def file_duration(db: Session, file_id: int) -> float | None:
    """The probed duration of the file in seconds, or ``None``."""
    duration: float | None = db.execute(
        select(MediaFile.duration).where(MediaFile.id == file_id)
    ).scalar()
    return duration


def set_thumbnail_path(db: Session, file_id: int, thumbnail_path: str) -> bool:
    """Point the file at its thumbnail object; ``False`` when the row is gone. Not committed."""
    result = db.execute(
        update(MediaFile)
        .where(MediaFile.id == file_id)
        .values(thumbnail_path=thumbnail_path)
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


def set_thumbnail_paths(db: Session, new_paths: Mapping[int, str]) -> None:
    """Point many files at their new thumbnail objects in one executemany. Not committed.

    A Core UPDATE with bound parameters, so a row deleted meanwhile is skipped instead of
    failing the batch (the ORM bulk-by-primary-key form raises ``StaleDataError`` for it).
    https://docs.sqlalchemy.org/en/20/tutorial/data_update.html#update-and-delete-with-executemany
    """
    if not new_paths:
        return
    table = cast(Table, MediaFile.__table__)
    db.execute(
        update(table)
        .where(table.c.id == bindparam("b_id"))
        .values(thumbnail_path=bindparam("b_path")),
        [{"b_id": file_id, "b_path": path} for file_id, path in new_paths.items()],
    )


def jpeg_thumbnail_page(db: Session, after_id: int, limit: int) -> list[Row[Any]]:
    """Up to ``limit`` finished upload files with a ``.jpg`` thumbnail, ids above ``after_id``.

    Rows are ``(id, thumbnail_path, storage_path)`` in id order.
    """
    return list(
        db.execute(
            select(MediaFile.id, MediaFile.thumbnail_path, MediaFile.storage_path)
            .where(
                MediaFile.thumbnail_path.like("%.jpg"),
                MediaFile.source_url.is_(None),
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.id > after_id,
            )
            .order_by(MediaFile.id)
            .limit(limit)
        ).all()
    )


def thumbnail_less_video_page(db: Session, after_id: int, limit: int) -> list[Row[Any]]:
    """Up to ``limit`` completed videos with no thumbnail, ids above ``after_id``.

    Rows are ``(id, user_id, storage_path)`` in id order.
    """
    return list(
        db.execute(
            select(MediaFile.id, MediaFile.user_id, MediaFile.storage_path)
            .where(
                MediaFile.id > after_id,
                MediaFile.status == FileStatus.COMPLETED,
                MediaFile.thumbnail_path.is_(None),
                MediaFile.content_type.like("video/%"),
                MediaFile.storage_path != "",
            )
            .order_by(MediaFile.id)
            .limit(limit)
        ).all()
    )
