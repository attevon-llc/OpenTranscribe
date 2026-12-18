"""Reads and the one write behind ``profile_embedding_service``.

Functions take the caller's session and never commit; the service owns the transaction.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile


def member_speakers_in_scope(db: Session, profile_id: int, file_ids: Any) -> list[Speaker]:
    """The profile's linked speakers whose file is among ``file_ids`` (a column or a list)."""
    return list(
        db.query(Speaker).filter(
            Speaker.profile_id == profile_id,
            Speaker.media_file_id.in_(file_ids),
        )
    )


def write_embedding_state(
    db: Session,
    profile_id: int,
    *,
    embedding_count: int,
    last_embedding_update: datetime | None,
    voice_state: Any,
) -> bool:
    """Persist the embedding bookkeeping by primary key; False when the profile is gone."""
    result = db.execute(
        update(SpeakerProfile)
        .where(SpeakerProfile.id == profile_id)
        .values(
            embedding_count=embedding_count,
            last_embedding_update=last_embedding_update,
            voice_state=voice_state,
        )
        .execution_options(synchronize_session=False)
    )
    return bool(getattr(result, "rowcount", 0))
