"""SQL of :mod:`app.services.live.voiceprint_events`: the uuids an event's scope HMACs are made of."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select

from app.models.organization import Organization
from app.models.user import User

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def user_uuid(db: Session, user_id: int) -> UUID | None:
    """The public uuid of a user, ``None`` when there is no such user."""
    return db.execute(select(User.uuid).where(User.id == user_id)).scalar_one_or_none()


def organization_uuid(db: Session, org_id: int) -> UUID | None:
    """The public uuid of an organization, ``None`` when there is none."""
    return db.execute(
        select(Organization.uuid).where(Organization.id == org_id)
    ).scalar_one_or_none()
