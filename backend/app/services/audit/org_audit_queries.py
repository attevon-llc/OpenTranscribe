"""The organization audit screen's Postgres reads: members by uuid, the scope set, labels.

Split from ``org_audit_view`` (which decides what a label may say) so each statement is
plan-tested over the library world (``tests/unit/accounts/test_user_query_plans.py``). Every read is
bounded by the organization: a label never comes from another tenant's row.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.organization import OrganizationMembership
from app.models.user import User


def member_id_for_uuid(db: Session, org_id: int, user_uuid: UUID | str) -> int | None:
    """The user id behind ``user_uuid`` if that user is a member of ``org_id``, else ``None``.

    An unknown uuid and a non-member's uuid answer the same, so the caller's refusal is not an
    oracle for who exists on the platform.
    """
    row = (
        db.query(User.id)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .filter(OrganizationMembership.organization_id == org_id, User.uuid == str(user_uuid))
        .first()
    )
    return int(row[0]) if row else None


def org_member_user_ids(db: Session, org_id: int) -> list[int]:
    """The user ids of every member of ``org_id`` (the audit-scope set)."""
    rows = (
        db.query(OrganizationMembership.user_id)
        .filter(OrganizationMembership.organization_id == org_id)
        .all()
    )
    return [int(r[0]) for r in rows]


def member_labels(db: Session, org_id: int, user_ids: set[int]) -> dict[int, str]:
    """``{user id: name or email}`` for those of ``user_ids`` still members of ``org_id``."""
    if not user_ids:
        return {}
    rows = (
        db.query(User.id, User.full_name, User.email)
        .join(OrganizationMembership, OrganizationMembership.user_id == User.id)
        .filter(OrganizationMembership.organization_id == org_id, User.id.in_(user_ids))
        .all()
    )
    return {int(r[0]): str(r[1] or r[2]) for r in rows}


def org_file_labels(db: Session, org_id: int, file_uuids: Iterable[str]) -> list[tuple[str, str]]:
    """``(uuid, title or filename)`` of those of ``file_uuids`` that are ``org_id``'s files."""
    rows = db.query(MediaFile.uuid, MediaFile.title, MediaFile.filename).filter(
        MediaFile.organization_id == org_id, MediaFile.uuid.in_(list(file_uuids))
    )
    return [(str(r[0]), str(r[1] or r[2] or "")) for r in rows]
