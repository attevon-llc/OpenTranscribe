"""Reads the OpenSearch repair and speaker-sync jobs make of the database.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile


def clustered_speakers(db: Session) -> list[Speaker]:
    """Every speaker that belongs to a cluster, in id order."""
    return list(
        db.scalars(select(Speaker).where(Speaker.cluster_id.isnot(None)).order_by(Speaker.id)).all()
    )


def media_file_ids_of_user(db: Session, user_id: int) -> set[int]:
    """The ids of every file the user owns."""
    return {int(i) for i in db.scalars(select(MediaFile.id).where(MediaFile.user_id == user_id))}


def speaker_profile_page(db: Session, after_id: int, limit: int) -> list[Any]:
    """The next ``limit`` speakers past ``after_id`` that name a profile or carry a display name."""
    return list(
        db.execute(
            select(
                Speaker.id,
                Speaker.uuid,
                Speaker.profile_id,
                Speaker.display_name,
                Speaker.verified,
                SpeakerProfile.uuid.label("profile_uuid"),
            )
            .outerjoin(SpeakerProfile, SpeakerProfile.id == Speaker.profile_id)
            .where(
                Speaker.id > after_id,
                or_(Speaker.profile_id.isnot(None), Speaker.display_name.isnot(None)),
            )
            .order_by(Speaker.id)
            .limit(limit)
        ).all()
    )
