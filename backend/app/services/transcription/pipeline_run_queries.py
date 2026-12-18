"""The reads and writes the transcription pipeline tasks make on a run's rows.

Each function takes the task's ``Session`` first and none commits: the task's own
``session_scope`` does, and the scope stays short (a task never holds a session across engine
calls, storage I/O or waits, ``app/tasks/CLAUDE.md``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.models.custom_vocabulary import CustomVocabulary
from app.models.media import MediaFile
from app.models.task import Task
from app.models.transcript_segment import TranscriptSegment
from app.models.user import User
from app.utils.db_helpers import org_stamp_is


def task_status(db: Session, task_id: str) -> str | None:
    """The status of run ``task_id``, or ``None`` when it has no row."""
    row = db.query(Task.status).filter(Task.id == task_id).first()
    return None if row is None else str(row[0])


def task_exists(db: Session, task_id: str) -> bool:
    """Whether run ``task_id`` already has a row."""
    return db.query(Task.id).filter(Task.id == task_id).first() is not None


def open_transcription_task(db: Session, file_id: int) -> Task | None:
    """An ``in_progress`` transcription run of the file, or ``None``."""
    return (
        db.query(Task)
        .filter(
            Task.media_file_id == file_id,
            Task.task_type == "transcription",
            Task.status == "in_progress",
        )
        .first()
    )


def newer_transcription_task_id(
    db: Session, file_id: int, task_id: str, created_at: datetime
) -> str | None:
    """The id of a transcription of ``file_id`` created after run ``task_id``, if there is one."""
    row = (
        db.query(Task.id)
        .filter(
            Task.media_file_id == file_id,
            Task.task_type == "transcription",
            Task.id != task_id,
            Task.created_at > created_at,
        )
        .first()
    )
    return None if row is None else str(row[0])


def require_file(db: Session, file_id: int) -> MediaFile:
    """The file with this primary key; raises ``NoResultFound`` when it is gone."""
    return db.query(MediaFile).filter(MediaFile.id == file_id).one()


def file_owner_id(db: Session, file_id: int) -> int | None:
    """The owner of the file with this primary key, or ``None`` when it is gone."""
    owner = db.query(MediaFile.user_id).filter(MediaFile.id == file_id).scalar()
    return None if owner is None else int(owner)


def file_owner_id_by_uuid(db: Session, file_uuid: str) -> int | None:
    """The owner of the file with this public UUID, or ``None`` when it is gone."""
    owner = db.query(MediaFile.user_id).filter(MediaFile.uuid == file_uuid).scalar()
    return None if owner is None else int(owner)


def file_organization_id(db: Session, file_id: int) -> int | None:
    """The tenant stamp of the file (``None`` for a personal file or a missing one)."""
    org = db.query(MediaFile.organization_id).filter(MediaFile.id == file_id).scalar()
    return None if org is None else int(org)


def user_public_uuid(db: Session, user_id: int) -> str | None:
    """The public UUID of a user, or ``None`` when the account is gone."""
    value = db.query(User.uuid).filter(User.id == user_id).scalar()
    return None if value is None else str(value)


def active_vocabulary_terms(db: Session, user_id: int, org_id: int | None) -> list[str]:
    """The active terms the user's file is transcribed with: their own plus the shared ones.

    ``org_id`` is the file's tenant: own terms stamped with it, and owner-less terms that are
    instance-wide or stamped with it.
    """
    shared_stamp: ColumnElement[bool] = CustomVocabulary.organization_id.is_(None)
    if org_id is not None:
        shared_stamp = shared_stamp | (CustomVocabulary.organization_id == org_id)
    rows = (
        db.query(CustomVocabulary.term)
        .filter(
            (
                (CustomVocabulary.user_id == user_id)
                & org_stamp_is(CustomVocabulary.organization_id, org_id)
            )
            | (CustomVocabulary.user_id.is_(None) & shared_stamp),
            CustomVocabulary.is_active.is_(True),
        )
        .all()
    )
    return [row.term for row in rows]


def count_file_segments(db: Session, file_id: int) -> int:
    """How many transcript segments the file holds."""
    return db.query(TranscriptSegment).filter(TranscriptSegment.media_file_id == file_id).count()


def bulk_insert_segments(db: Session, records: Sequence[dict[str, Any]]) -> None:
    """Insert every segment record in one statement (an executemany); the caller commits."""
    db.execute(insert(TranscriptSegment), list(records))


__all__ = [
    "active_vocabulary_terms",
    "bulk_insert_segments",
    "count_file_segments",
    "file_organization_id",
    "file_owner_id",
    "file_owner_id_by_uuid",
    "newer_transcription_task_id",
    "open_transcription_task",
    "require_file",
    "task_exists",
    "task_status",
    "user_public_uuid",
]
