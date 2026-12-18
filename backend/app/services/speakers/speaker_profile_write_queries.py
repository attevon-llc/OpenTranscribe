"""Statements that lock or stamp speaker profiles. Functions take a ``Session``; none commits."""

from collections.abc import Collection

from sqlalchemy import func
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.speaker import SpeakerProfile


def profile_for_update(db: Session, profile_id: int) -> SpeakerProfile:
    """The profile row, locked until the caller's transaction ends; raises if it is gone."""
    return db.query(SpeakerProfile).filter(SpeakerProfile.id == profile_id).with_for_update().one()


def stamp_last_interaction(db: Session, profile_ids: Collection[int]) -> None:
    """``last_interaction_at = now()`` on these profiles in one statement."""
    db.execute(
        update(SpeakerProfile)
        .where(SpeakerProfile.id.in_(list(profile_ids)))
        .values(last_interaction_at=func.now())
        .execution_options(synchronize_session=False)
    )
