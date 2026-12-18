"""SQL of the scheduled-erasure notices (#1105, #1104).

The repository layer of :mod:`app.services.privacy.erasure_notifications`. Every function takes the
session first and never commits. Plans: ``tests/unit/privacy/test_erasure_notification_plans.py``.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry
from app.models.organization import OrganizationMembership
from app.models.user import User


def organization_admin_ids(db: Session, organization_id: int) -> set[int]:
    """The ids of an organization's administrators."""
    return {
        int(r[0])
        for r in db.query(OrganizationMembership.user_id).filter(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == "org:admin",
        )
    }


def admin_ids_of_member_organizations(db: Session, user_id: int) -> set[int]:
    """The administrators of every organization ``user_id`` belongs to."""
    member_orgs = db.query(OrganizationMembership.organization_id).filter(
        OrganizationMembership.user_id == user_id
    )
    return {
        int(r[0])
        for r in db.query(OrganizationMembership.user_id).filter(
            OrganizationMembership.organization_id.in_(member_orgs),
            OrganizationMembership.role == "org:admin",
        )
    }


def active_recipients(db: Session, user_ids: Collection[int]) -> list[tuple[int, str | None]]:
    """``(user_id, email)`` of those of ``user_ids`` whose account is active."""
    rows = (
        db.query(User.id, User.email).filter(User.id.in_(user_ids), User.is_active.is_(True)).all()
    )
    return [(int(r.id), r.email) for r in rows]


def reminder_candidates(
    db: Session,
    subject_types: Collection[str],
    now: datetime,
    window_end: datetime,
) -> list[ErasureLedgerEntry]:
    """Scheduled, non-self-service erasures that run after ``now`` and by ``window_end``."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.subject_type.in_(subject_types),
            ErasureLedgerEntry.actor_kind != "data_subject",
            ErasureLedgerEntry.status == "deferred",
            ErasureLedgerEntry.deferred_reason == "grace_period",
            ErasureLedgerEntry.scheduled_for > now,
            ErasureLedgerEntry.scheduled_for <= window_end,
        )
        .all()
    )
