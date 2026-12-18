"""The existence checks of the erasure reconciliation sweep: the repository layer."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry
from app.models.organization import Organization
from app.models.user import User


def user_exists(db: Session, user_id: int, user_uuid: UUID | str) -> bool:
    """Whether a user row has this id AND uuid (a restored dump rewinds the id sequence)."""
    return bool(
        db.execute(select(exists().where(User.id == user_id, User.uuid == user_uuid))).scalar()
    )


def organization_exists(db: Session, organization_id: int, organization_uuid: UUID | str) -> bool:
    """Whether an organization row has this id AND uuid."""
    return bool(
        db.execute(
            select(
                exists().where(
                    Organization.id == organization_id, Organization.uuid == organization_uuid
                )
            )
        ).scalar()
    )


def ledger_entry_by_id(db: Session, entry_id: int) -> ErasureLedgerEntry | None:
    """The erasure ledger entry with this primary key, or ``None``."""
    return (
        db.execute(select(ErasureLedgerEntry).where(ErasureLedgerEntry.id == entry_id))
        .scalars()
        .first()
    )
