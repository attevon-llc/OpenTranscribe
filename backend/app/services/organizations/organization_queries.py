"""Statements over organizations, their memberships and owners.

Repository layer of ``services/organizations``: every function takes the session first and
never commits. Ownership rules (who may become owner, the audit event) stay in
``organization_owner``.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import exists
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.organization_policy import OrganizationPolicy
from app.models.user import User


def owner_user_id(db: Session, organization_id: int) -> int | None:
    """The organization's owner, or None when it has none."""
    owner: int | None = db.scalar(
        select(Organization.owner_user_id).where(Organization.id == organization_id)
    )
    return owner


def owner_user_uuid(db: Session, organization_id: int) -> UUID | None:
    """The owner's public uuid, or None when the organization has no owner."""
    owner: UUID | None = db.scalar(
        select(User.uuid)
        .join(Organization, Organization.owner_user_id == User.id)
        .where(Organization.id == organization_id)
    )
    return owner


def user_uuid_by_id(db: Session, user_id: int) -> UUID | None:
    """A user's public uuid, or None."""
    found: UUID | None = db.scalar(select(User.uuid).where(User.id == user_id))
    return found


def user_by_uuid(db: Session, user_uuid: UUID) -> User | None:
    """The user with this public uuid, or None."""
    return db.scalars(select(User).where(User.uuid == user_uuid)).first()


def lock_organization(db: Session, organization_id: int) -> Organization | None:
    """The organization row, locked ``FOR UPDATE`` until the caller's transaction ends."""
    return db.scalars(
        select(Organization).where(Organization.id == organization_id).with_for_update()
    ).first()


def get_organization(db: Session, organization_id: int) -> Organization | None:
    """The organization row, or None."""
    return db.scalars(select(Organization).where(Organization.id == organization_id)).first()


def is_org_admin(db: Session, organization_id: int, user_id: int) -> bool:
    """Whether the user holds an ``org:admin`` membership of this organization."""
    return bool(
        db.scalar(
            select(
                exists().where(
                    OrganizationMembership.organization_id == organization_id,
                    OrganizationMembership.user_id == user_id,
                    OrganizationMembership.role == "org:admin",
                )
            )
        )
    )


def first_active_membership_org_id(db: Session, user_id: int) -> int | None:
    """The organization id of the user's oldest membership in an active organization."""
    found: int | None = db.scalar(
        select(OrganizationMembership.organization_id)
        .join(Organization, Organization.id == OrganizationMembership.organization_id)
        .where(OrganizationMembership.user_id == user_id, Organization.is_active.is_(True))
        .order_by(OrganizationMembership.id.asc())
        .limit(1)
    )
    return found


def find_active_org_by_external_id(db: Session, external_org_id: str) -> Organization | None:
    """The active organization mirrored from the identity provider's ``external_org_id``."""
    return db.scalars(
        select(Organization)
        .where(Organization.external_org_id == external_org_id, Organization.is_active.is_(True))
        .order_by(Organization.id)
        .limit(1)
    ).first()


def find_membership(
    db: Session, organization_id: int, user_id: int
) -> OrganizationMembership | None:
    """The user's membership row in this organization, or ``None``."""
    return db.scalars(
        select(OrganizationMembership)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.user_id == user_id,
        )
        .order_by(OrganizationMembership.id)
        .limit(1)
    ).first()


def is_org_member(db: Session, user_id: int) -> bool:
    """Whether the account belongs to any organization."""
    return bool(db.scalar(select(exists().where(OrganizationMembership.user_id == user_id))))


def stored_floor_row(db: Session, organization_id: int) -> Any | None:
    """The six ``floor_*`` columns of the organization's policy row, or None without one."""
    return db.execute(
        select(
            OrganizationPolicy.floor_forced_categories,
            OrganizationPolicy.floor_forced_pii_entities,
            OrganizationPolicy.floor_forced_custom_words,
            OrganizationPolicy.floor_toxicity_threshold,
            OrganizationPolicy.floor_export_redacted,
            OrganizationPolicy.floor_redact_before_llm,
        ).where(OrganizationPolicy.organization_id == organization_id)
    ).first()
