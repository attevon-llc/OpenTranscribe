"""Statements behind creating, deciding and resolving support-access grants (issue #1122).

Repository layer: the session comes first and nothing commits; the lifecycle commits.
Listing lives in ``support_access_queries``, which depends on the grant status helpers, so
the lookups the status helpers themselves need are here.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.support_access import SupportAccessGrant
from app.models.user import User


def active_organization_by_uuid(
    db: Session, organization_uuid: uuid_pkg.UUID
) -> Organization | None:
    """The active organization with this public uuid, or None."""
    return db.scalars(
        select(Organization).where(
            Organization.uuid == organization_uuid, Organization.is_active.is_(True)
        )
    ).first()


def user_by_uuid(db: Session, user_uuid: uuid_pkg.UUID) -> User | None:
    """The user with this public uuid, or None."""
    return db.scalars(select(User).where(User.uuid == user_uuid)).first()


def active_org_admin_ids(db: Session, organization_id: int) -> list[int]:
    """Ids of the organization's active ``org:admin`` members."""
    rows = db.execute(
        select(OrganizationMembership.user_id)
        .join(User, User.id == OrganizationMembership.user_id)
        .where(
            OrganizationMembership.organization_id == organization_id,
            OrganizationMembership.role == "org:admin",
            User.is_active.is_(True),
        )
        .order_by(OrganizationMembership.user_id)
    )
    return [int(r[0]) for r in rows]


def grant_by_uuid(db: Session, grant_uuid: uuid_pkg.UUID) -> SupportAccessGrant | None:
    """The grant with this public uuid, or None."""
    return db.scalars(
        select(SupportAccessGrant).where(SupportAccessGrant.uuid == grant_uuid)
    ).first()


def organization_is_active(db: Session, organization_id: int) -> bool:
    """Whether the organization exists and is active."""
    org = db.get(Organization, organization_id)
    return org is not None and bool(org.is_active)


def user_is_active(db: Session, user_id: int) -> bool:
    """Whether the user exists and is active."""
    user = db.get(User, user_id)
    return user is not None and bool(user.is_active)


def decide_grant(db: Session, grant_id: int, values: Mapping[str, Any], cutoff: datetime) -> bool:
    """Apply a decision iff the grant is still undecided, unrevoked and requested after ``cutoff``.

    One conditional UPDATE, so two approvers (or an approver racing a revoke) cannot both win.
    Returns whether this call won; the caller commits.
    """
    result = db.execute(
        update(SupportAccessGrant)
        .where(
            SupportAccessGrant.id == grant_id,
            SupportAccessGrant.decision.is_(None),
            SupportAccessGrant.grant_mode == "approved",
            SupportAccessGrant.revoked_at.is_(None),
            SupportAccessGrant.requested_at > cutoff,
        )
        .values(**values)
        .returning(SupportAccessGrant.id)
    )
    return result.first() is not None


def revoke_grant(db: Session, grant_id: int, *, revoked_at: datetime, revoked_by: int) -> bool:
    """Mark the grant revoked iff it is not already. True when this call did it; caller commits."""
    result = db.execute(
        update(SupportAccessGrant)
        .where(SupportAccessGrant.id == grant_id, SupportAccessGrant.revoked_at.is_(None))
        .values(revoked_at=revoked_at, revoked_by_user_id=revoked_by)
        .returning(SupportAccessGrant.id)
    )
    return result.first() is not None
