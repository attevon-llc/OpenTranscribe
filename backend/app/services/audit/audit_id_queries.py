"""The public ids behind the integer keys an audit event stores, one set-based read per table.

Audit documents in OpenSearch are append-only and carry ``user_id`` / ``target_user_id`` /
``organization_id`` as integers. The read path maps them to uuids before a response leaves the
server (``audit_public_ids``); these are its two statements, each served by the primary key.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.organization import Organization
from app.models.user import User


def user_uuids_for_ids(db: Session, user_ids: Collection[int]) -> dict[int, str]:
    """``{user id: uuid}`` for those of ``user_ids`` that still exist."""
    if not user_ids:
        return {}
    rows = db.execute(select(User.id, User.uuid).where(User.id.in_(list(user_ids))))
    return {int(row[0]): str(row[1]) for row in rows}


def organization_uuids_for_ids(db: Session, org_ids: Collection[int]) -> dict[int, str]:
    """``{organization id: uuid}`` for those of ``org_ids`` that still exist."""
    if not org_ids:
        return {}
    rows = db.execute(
        select(Organization.id, Organization.uuid).where(Organization.id.in_(list(org_ids)))
    )
    return {int(row[0]): str(row[1]) for row in rows}
