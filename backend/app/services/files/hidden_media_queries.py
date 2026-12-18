"""Statements behind the per-user hide of media files (``user_hidden_media``).

Every function takes the caller's ``Session`` first; none commits.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import func
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.hidden_media import UserHiddenMedia
from app.models.media import MediaFile


def hidden_file_uuids(db: Session, user_id: int) -> list[str]:
    """Every file uuid the user has hidden, unordered."""
    rows = (
        db.query(MediaFile.uuid)
        .join(UserHiddenMedia, UserHiddenMedia.media_file_id == MediaFile.id)
        .filter(UserHiddenMedia.user_id == user_id)
        .all()
    )
    return [str(r[0]) for r in rows]


def hidden_ids_among(db: Session, user_id: int, file_ids: Collection[int]) -> set[int]:
    """Which of ``file_ids`` the user has hidden."""
    rows = (
        db.query(UserHiddenMedia.media_file_id)
        .filter(UserHiddenMedia.user_id == user_id, UserHiddenMedia.media_file_id.in_(file_ids))
        .all()
    )
    return {int(r[0]) for r in rows}


def lock_user_hides(db: Session, namespace: int, user_id: int) -> None:
    """Take the transaction-scoped advisory lock that serialises one user's hides."""
    db.execute(text("SELECT pg_advisory_xact_lock(:ns, :uid)"), {"ns": namespace, "uid": user_id})


def count_hidden(db: Session, user_id: int) -> int:
    """How many files the user has hidden."""
    return (
        db.query(func.count())
        .select_from(UserHiddenMedia)
        .filter(UserHiddenMedia.user_id == user_id)
        .scalar()
    ) or 0


def insert_hidden(db: Session, user_id: int, file_ids: list[int]) -> None:
    """Hide ``file_ids`` for the user; rows already present are left alone."""
    db.execute(
        pg_insert(UserHiddenMedia)
        .values([{"user_id": user_id, "media_file_id": fid} for fid in file_ids])
        .on_conflict_do_nothing(index_elements=["user_id", "media_file_id"])
    )


def delete_hidden(db: Session, user_id: int, file_ids: Collection[int]) -> int:
    """Unhide ``file_ids`` for the user; returns how many rows were removed."""
    return int(
        db.query(UserHiddenMedia)
        .filter(UserHiddenMedia.user_id == user_id, UserHiddenMedia.media_file_id.in_(file_ids))
        .delete(synchronize_session=False)
    )
