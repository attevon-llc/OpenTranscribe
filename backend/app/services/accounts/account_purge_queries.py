"""The reads behind an account purge plan: object-storage and OpenSearch addresses, as columns.

Column-only rows, never ORM instances: an escaping instance lazy-loads, which would reopen a
transaction in the middle of the caller's external-copy phase. No function commits.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCluster
from app.models.speaker import SpeakerProfile


def media_file_addresses(db: Session, user_id: int) -> list[Any]:
    """Rows of the storage columns of every file the account owns."""
    return (
        db.query(
            MediaFile.id,
            MediaFile.uuid,
            MediaFile.filename,
            MediaFile.storage_path,
            MediaFile.thumbnail_path,
            MediaFile.playback_path,
        )
        .filter(MediaFile.user_id == user_id)
        .all()
    )


def avatar_paths(db: Session, user_id: int) -> list[Any]:
    """One-column rows of the account's non-null speaker-profile avatar paths."""
    return (
        db.query(SpeakerProfile.avatar_path)
        .filter(SpeakerProfile.user_id == user_id, SpeakerProfile.avatar_path.isnot(None))
        .all()
    )


def speaker_uuids(db: Session, user_id: int) -> list[Any]:
    """One-column rows of the account's speaker UUIDs."""
    return db.query(Speaker.uuid).filter(Speaker.user_id == user_id).all()


def profile_uuids(db: Session, user_id: int) -> list[Any]:
    """One-column rows of the account's speaker-profile UUIDs."""
    return db.query(SpeakerProfile.uuid).filter(SpeakerProfile.user_id == user_id).all()


def cluster_uuids(db: Session, user_id: int) -> list[Any]:
    """One-column rows of the account's speaker-cluster UUIDs."""
    return db.query(SpeakerCluster.uuid).filter(SpeakerCluster.user_id == user_id).all()
