"""SQL of self-service and scheduled (grace-period) erasure (#1354, #1105).

The repository layer of :mod:`app.services.privacy.scheduled_erasure_service` and
:mod:`app.services.privacy.self_erasure_service`. Every function takes the session first and never
commits. Plans: ``tests/unit/privacy/test_scheduled_erasure_plans.py``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.models.erasure import ErasureLedgerEntry
from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.user import User

if TYPE_CHECKING:
    import uuid as uuid_pkg
    from collections.abc import Collection
    from collections.abc import Sequence

    from sqlalchemy.engine import Row

#: The scopes an organization admin may schedule, list and cancel.
ORG_SUBJECT_TYPES = ("org_member", "organization")


def open_request(
    db: Session, subject_type: str, user_id: int | None, organization_id: int | None
) -> ErasureLedgerEntry | None:
    """The open scheduled erasure of this subject, if any (the v464 unique index's key)."""
    query = db.query(ErasureLedgerEntry).filter(
        ErasureLedgerEntry.subject_type == subject_type,
        ErasureLedgerEntry.status == "deferred",
        ErasureLedgerEntry.deferred_reason == "grace_period",
    )
    for column, value in (
        (ErasureLedgerEntry.subject_user_id, user_id),
        (ErasureLedgerEntry.subject_organization_id, organization_id),
    ):
        query = query.filter(column.is_(None) if value is None else column == value)
    return query.first()


def open_entries_for_organization(db: Session, organization_id: int) -> list[ErasureLedgerEntry]:
    """An organization's open scheduled erasures (its members' and its own), soonest first."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.subject_type.in_(ORG_SUBJECT_TYPES),
            ErasureLedgerEntry.subject_organization_id == organization_id,
            ErasureLedgerEntry.status == "deferred",
            ErasureLedgerEntry.deferred_reason == "grace_period",
        )
        .order_by(ErasureLedgerEntry.scheduled_for.asc(), ErasureLedgerEntry.id.asc())
        .all()
    )


def find_organization_entry(
    db: Session, organization_id: int, ledger_uuid: uuid_pkg.UUID
) -> ErasureLedgerEntry | None:
    """A scheduled erasure of this organization (or one of its members) by uuid, else None."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.uuid == ledger_uuid,
            ErasureLedgerEntry.subject_type.in_(ORG_SUBJECT_TYPES),
            ErasureLedgerEntry.subject_organization_id == organization_id,
        )
        .first()
    )


def user_by_uuid(db: Session, user_uuid: str) -> User | None:
    """The user with this uuid, or None."""
    return db.query(User).filter(User.uuid == user_uuid).first()


def is_organization_member(db: Session, organization_id: int, user_id: int) -> bool:
    """Whether the user is a member of the organization."""
    row = (
        db.query(OrganizationMembership.user_id)
        .filter(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user_id,
        )
        .first()
    )
    return row is not None


def member_names(db: Session, organization_id: int, user_ids: Collection[int]) -> list[Row]:
    """``(id, full_name, email)`` of those of ``user_ids`` who are members of the organization."""
    return (
        db.query(User.id, User.full_name, User.email)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .filter(
            OrganizationMembership.organization_id == organization_id,
            User.id.in_(user_ids),
        )
        .all()
    )


def get_organization(db: Session, organization_id: int) -> Organization | None:
    """The organization row, or None."""
    return db.get(Organization, organization_id)


def lock_active_super_admin_ids(db: Session) -> Sequence[Row]:
    """Every active super administrator id, row-locked in id order (no two executions deadlock)."""
    return (
        db.query(User.id)
        .filter(User.role == "super_admin", User.is_active.is_(True))
        .order_by(User.id)
        .with_for_update()
        .all()
    )


def user_ids_being_erased(db: Session, user_ids: Collection[int]) -> set[int]:
    """Those of ``user_ids`` whose own erasure is already ``pending``."""
    return {
        int(r[0])
        for r in db.query(ErasureLedgerEntry.subject_user_id).filter(
            ErasureLedgerEntry.subject_type == "user",
            ErasureLedgerEntry.status == "pending",
            ErasureLedgerEntry.subject_user_id.in_(user_ids),
        )
    }


def lock_entry(db: Session, entry_id: int) -> ErasureLedgerEntry | None:
    """The ledger entry by id under a row lock (``FOR UPDATE``), or None."""
    return db.get(ErasureLedgerEntry, entry_id, with_for_update=True)


def latest_self_request(db: Session, user_id: int) -> ErasureLedgerEntry | None:
    """The user's most recent self-service ledger entry, whatever its state."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.subject_type == "user",
            ErasureLedgerEntry.subject_user_id == user_id,
            ErasureLedgerEntry.actor_kind == "data_subject",
        )
        .order_by(ErasureLedgerEntry.requested_at.desc(), ErasureLedgerEntry.id.desc())
        .first()
    )


def self_request_by_uuid(
    db: Session, user_id: int, entry_uuid: uuid_pkg.UUID
) -> ErasureLedgerEntry | None:
    """The user's own self-service ledger entry with this uuid, or None."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.uuid == entry_uuid,
            ErasureLedgerEntry.subject_type == "user",
            ErasureLedgerEntry.subject_user_id == user_id,
            ErasureLedgerEntry.actor_kind == "data_subject",
        )
        .first()
    )


def other_active_super_admin_exists(db: Session, user_id: int) -> bool:
    """Whether another active super administrator than ``user_id`` exists."""
    row = (
        db.query(User.id)
        .filter(User.role == "super_admin", User.is_active.is_(True), User.id != user_id)
        .first()
    )
    return row is not None
