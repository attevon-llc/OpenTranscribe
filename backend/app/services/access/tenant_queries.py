"""Statements behind the tenant gates: organization probes and group-membership counts.

Repository layer of ``services/access``: the session comes first and nothing commits. The SQL
predicates a caller embeds in its own statement stay in ``tenant_sharing``.
"""

from __future__ import annotations

from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models.group import UserGroupMember
from app.models.organization import Organization
from app.models.organization import OrganizationMembership


def active_orgs_exist(db: Session) -> bool:
    """Whether any organization is active (the evidence that a deployment is multi-tenant)."""
    return bool(db.scalar(select(exists().where(Organization.is_active.is_(True)))))


def evaluate(db: Session, predicate: ColumnElement[bool]) -> bool:
    """The truth value of a row-free predicate (``EXISTS (...)``) as the database sees it."""
    return bool(db.scalar(select(predicate)))


def group_members_outside_org(db: Session, group_id: int, org_id: int) -> int:
    """How many members of the group are NOT members of the organization."""
    count: int = (
        db.scalar(
            select(func.count())
            .select_from(UserGroupMember)
            .where(
                UserGroupMember.group_id == group_id,
                ~exists().where(
                    OrganizationMembership.user_id == UserGroupMember.user_id,
                    OrganizationMembership.organization_id == org_id,
                ),
            )
        )
        or 0
    )
    return count


def group_members_in_any_org(db: Session, group_id: int) -> int:
    """How many members of the group belong to at least one organization."""
    count: int = (
        db.scalar(
            select(func.count())
            .select_from(UserGroupMember)
            .where(
                UserGroupMember.group_id == group_id,
                exists().where(OrganizationMembership.user_id == UserGroupMember.user_id),
            )
        )
        or 0
    )
    return count
