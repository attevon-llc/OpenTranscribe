"""The one lookup behind ``uuid_helpers``: a row of any hybrid-ID model by its public uuid."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session


def find_by_uuid[T](db: Session, model: type[T], uuid: UUID) -> T | None:
    """The row of ``model`` with this public uuid (unique), or None."""
    return db.scalars(select(model).filter_by(uuid=uuid)).first()
