"""Lookups the file-scoped Celery tasks make: the repository layer.

Every function takes the task's ``Session`` first and none commits. Reads project the columns
the task uses, so the ``waveform_data`` and ``metadata_*`` JSONB of a media file is not loaded.
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from typing import cast

from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import Table
from sqlalchemy import bindparam
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.core.enums import FileStatus
from app.models.media import MediaFile


def file_id_for_uuid(db: Session, file_uuid: Any) -> int | None:
    """The primary key of the file with this public UUID, or ``None`` when it is gone."""
    file_id = db.execute(select(MediaFile.id).where(MediaFile.uuid == str(file_uuid))).scalar()
    return None if file_id is None else int(file_id)


def file_ref_row(
    db: Session, *, file_id: int | None = None, file_uuid: str | None = None
) -> Row[Any] | None:
    """``(id, uuid, user_id)`` of the file with this primary key or public UUID, or ``None``."""
    stmt = select(MediaFile.id, MediaFile.uuid, MediaFile.user_id)
    stmt = (
        stmt.where(MediaFile.id == file_id)
        if file_id is not None
        else stmt.where(MediaFile.uuid == str(file_uuid))
    )
    return db.execute(stmt).first()


#: Rows that can never produce a fingerprint.
_FINGERPRINT_SKIP = (FileStatus.ERROR, FileStatus.CANCELLED, FileStatus.ORPHANED)


def fingerprintable_count(db: Session) -> int:
    """Files that have a stored object and are not in a terminal-failed state."""
    count = db.execute(
        select(func.count())
        .select_from(MediaFile)
        .where(
            MediaFile.storage_path.isnot(None),
            MediaFile.storage_path != "",
            MediaFile.status.notin_(_FINGERPRINT_SKIP),
        )
    ).scalar_one()
    return int(count)


def fingerprint_page(db: Session, after_id: int, limit: int) -> list[Row[Any]]:
    """Up to ``limit`` fingerprintable files after ``after_id``, in id order.

    Rows are ``(id, uuid, storage_path, file_size)``.
    """
    return list(
        db.execute(
            select(MediaFile.id, MediaFile.uuid, MediaFile.storage_path, MediaFile.file_size)
            .where(
                MediaFile.id > after_id,
                MediaFile.storage_path.isnot(None),
                MediaFile.storage_path != "",
                MediaFile.status.notin_(_FINGERPRINT_SKIP),
            )
            .order_by(MediaFile.id)
            .limit(limit)
        ).all()
    )


def set_imohashes(db: Session, fingerprints: Mapping[int, str]) -> None:
    """Store the fingerprints of many files in one executemany. Not committed."""
    if not fingerprints:
        return
    table = cast(Table, MediaFile.__table__)
    db.execute(
        update(table).where(table.c.id == bindparam("b_id")).values(imohash=bindparam("b_hash")),
        [{"b_id": file_id, "b_hash": value} for file_id, value in fingerprints.items()],
    )


def pending_uploads_before(db: Session, cutoff: datetime) -> list[MediaFile]:
    """Files still ``PENDING`` whose upload started before ``cutoff`` (the orphan sweep's scan)."""
    return list(
        db.execute(
            select(MediaFile).where(
                MediaFile.status == FileStatus.PENDING, MediaFile.upload_time < cutoff
            )
        )
        .scalars()
        .all()
    )


def lock_pending_file(db: Session, file_id: int) -> MediaFile | None:
    """The file under a row lock when it is STILL pending.

    ``None`` when it finished or another transaction holds it (``FOR UPDATE SKIP LOCKED``).
    """
    return (
        db.execute(
            select(MediaFile)
            .where(MediaFile.id == file_id, MediaFile.status == FileStatus.PENDING)
            .with_for_update(skip_locked=True)
        )
        .scalars()
        .first()
    )


def expired_file_candidates(
    db: Session,
    statuses: Collection[str],
    query_cutoff: datetime,
    guard: ColumnElement[bool],
) -> list[Row[Any]]:
    """The retention sweep's candidates: ``statuses`` and ``guard`` met, expired by ``query_cutoff``.

    A file expires when it finished (or, with no finish time, was uploaded) before the cutoff.
    Rows are ``(id, uuid, organization_id, completed_at, upload_time)``.
    """
    return list(
        db.execute(
            select(
                MediaFile.id,
                MediaFile.uuid,
                MediaFile.organization_id,
                MediaFile.completed_at,
                MediaFile.upload_time,
            ).where(
                MediaFile.status.in_(list(statuses)),
                guard,
                ((MediaFile.completed_at.isnot(None)) & (MediaFile.completed_at < query_cutoff))
                | ((MediaFile.completed_at.is_(None)) & (MediaFile.upload_time < query_cutoff)),
            )
        ).all()
    )


def file_with_speakers(db: Session, file_id: int) -> MediaFile | None:
    """The file with its speakers eager-loaded, so a delete walking them runs no query per row."""
    return (
        db.execute(
            select(MediaFile)
            .options(selectinload(MediaFile.speakers))
            .where(MediaFile.id == file_id)
        )
        .scalars()
        .first()
    )


def download_source(db: Session, file_id: int, *, include_quarantined: bool) -> Row[Any] | None:
    """A downloadable file as ``(uuid, filename, storage_path, live)``, or ``None``.

    ``None`` when it is gone or unavailable: deleted and quarantined look the same to the caller.
    """
    from app.services.files.file_availability import exclude_unavailable

    return exclude_unavailable(
        db.query(MediaFile.uuid, MediaFile.filename, MediaFile.storage_path, MediaFile.live).filter(
            MediaFile.id == file_id
        ),
        include_quarantined=include_quarantined,
    ).first()
