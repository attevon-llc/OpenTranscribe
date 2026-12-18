"""SQL of the erasure index reconcile (#1355).

The repository layer of :mod:`app.services.privacy.erasure_index_reconcile`. Every function takes
the session first and never commits, and answers for a whole page of ids with one statement, so a
page of 500 ledger entries costs the same handful of statements as one. Plans:
``tests/unit/privacy/test_erasure_index_plans.py``.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry
from app.models.organization import Organization
from app.models.user import User


def existing_user_ids(db: Session, user_ids: Collection[int]) -> set[int]:
    """Those of ``user_ids`` whose user row exists."""
    if not user_ids:
        return set()
    return {int(r[0]) for r in db.query(User.id).filter(User.id.in_(user_ids))}


def existing_organization_ids(db: Session, organization_ids: Collection[int]) -> set[int]:
    """Those of ``organization_ids`` whose organization row exists."""
    if not organization_ids:
        return set()
    return {
        int(r[0]) for r in db.query(Organization.id).filter(Organization.id.in_(organization_ids))
    }


def entries_by_id(db: Session, entry_ids: Collection[int]) -> dict[int, ErasureLedgerEntry]:
    """The ledger entries with these ids, keyed by id (an unknown id is absent)."""
    if not entry_ids:
        return {}
    rows = db.query(ErasureLedgerEntry).filter(ErasureLedgerEntry.id.in_(entry_ids)).all()
    return {int(e.id): e for e in rows}
