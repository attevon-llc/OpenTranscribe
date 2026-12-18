"""Reads of the trash and quarantine state of media files, for ``file_availability``.

Each statement takes the caller's ``Session`` and the predicate or keys it filters by; none
commits. The availability rule itself (what counts as unavailable) stays in
``file_availability``, which hands its predicate in.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import Row
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models.media import MediaFile


def unavailable_uuids(
    db: Session, file_uuids: Collection[Any], unavailable: ColumnElement[bool]
) -> list[Row[Any]]:
    """The rows (``uuid``) among ``file_uuids`` that meet ``unavailable``."""
    return db.query(MediaFile.uuid).filter(MediaFile.uuid.in_(file_uuids), unavailable).all()


def states_by_ids(db: Session, file_ids: Collection[int]) -> list[Row[Any]]:
    """``(id, deleted_at, is_quarantined)`` of each existing file among ``file_ids``."""
    return (
        db.query(MediaFile.id, MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(MediaFile.id.in_(file_ids))
        .all()
    )


def unavailable_states(db: Session, unavailable: ColumnElement[bool]) -> list[Row[Any]]:
    """``(id, deleted_at, is_quarantined)`` of every file meeting ``unavailable``, by id."""
    return (
        db.query(MediaFile.id, MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(unavailable)
        .order_by(MediaFile.id)
        .all()
    )


def state_by_id(db: Session, file_id: int) -> Row[Any] | None:
    """``(deleted_at, is_quarantined)`` of one file by primary key, or None."""
    return (
        db.query(MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(MediaFile.id == file_id)
        .first()
    )


def state_by_uuid(db: Session, file_uuid: UUID) -> Row[Any] | None:
    """``(deleted_at, is_quarantined)`` of one file by public uuid, or None."""
    return (
        db.query(MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(MediaFile.uuid == file_uuid)
        .first()
    )


def states_by_uuids(db: Session, file_uuids: Collection[UUID]) -> list[Row[Any]]:
    """``(uuid, deleted_at, is_quarantined)`` of each existing file among ``file_uuids``."""
    return (
        db.query(MediaFile.uuid, MediaFile.deleted_at, MediaFile.is_quarantined)
        .filter(MediaFile.uuid.in_(file_uuids))
        .all()
    )
