"""Statements behind the account-removal grace period (ledger entries of administrator removals)."""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Collection
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry
from app.models.user import User


def open_removals(db: Session, actor_kinds: Collection[str]) -> Sequence[ErasureLedgerEntry]:
    """Administrator-initiated account removals waiting out their grace, soonest first."""
    return db.scalars(
        select(ErasureLedgerEntry)
        .where(
            ErasureLedgerEntry.subject_type == "user",
            ErasureLedgerEntry.status == "deferred",
            ErasureLedgerEntry.deferred_reason == "grace_period",
            ErasureLedgerEntry.actor_kind.in_(actor_kinds),
        )
        .order_by(ErasureLedgerEntry.scheduled_for.asc(), ErasureLedgerEntry.id.asc())
    ).all()


def display_names(db: Session, user_ids: Collection[int]) -> dict[int, str]:
    """Display label (name, else email) of each user id."""
    if not user_ids:
        return {}
    rows = db.execute(select(User.id, User.full_name, User.email).where(User.id.in_(user_ids)))
    return {int(r.id): str(r.full_name or r.email) for r in rows}


def find_removal(
    db: Session, ledger_uuid: uuid_pkg.UUID, actor_kinds: Collection[str]
) -> ErasureLedgerEntry | None:
    """An administrator's account removal by ledger uuid (open or not), else None."""
    return db.scalars(
        select(ErasureLedgerEntry)
        .where(
            ErasureLedgerEntry.uuid == ledger_uuid,
            ErasureLedgerEntry.subject_type == "user",
            ErasureLedgerEntry.actor_kind.in_(actor_kinds),
        )
        .order_by(ErasureLedgerEntry.id)
        .limit(1)
    ).first()


def get_user(db: Session, user_id: int) -> User | None:
    """The user row by integer id, or None."""
    return db.get(User, user_id)
