"""SQL behind ``policy_admin``: an organization's policy row, a person's switch row (issue #1280).

The repository layer of the write side the routes share: helpers take the session first and never
commit (``policy_admin`` owns each transaction). Plans are pinned by
``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import Row
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.models.organization import Organization
from app.models.organization_policy import OrganizationPolicy
from app.models.prompt import UserSetting

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def organization_public_uuid(db: Session, organization_id: int) -> uuid_pkg.UUID | None:
    """The public uuid of an organization (primary key), or None for an unknown id."""
    value: uuid_pkg.UUID | None = db.scalar(
        select(Organization.uuid).where(Organization.id == organization_id)
    )
    return value


def user_setting_value(db: Session, user_id: int, key: str) -> Row[Any] | None:
    """``(setting_value,)`` of one per-user setting (``user_id``, ``setting_key``), or None."""
    return db.execute(
        select(UserSetting.setting_value).where(
            UserSetting.user_id == user_id, UserSetting.setting_key == key
        )
    ).first()


def user_setting_row(db: Session, user_id: int, key: str) -> UserSetting | None:
    """The ``UserSetting`` row of one per-user setting, or None."""
    return db.execute(
        select(UserSetting).where(UserSetting.user_id == user_id, UserSetting.setting_key == key)
    ).scalar_one_or_none()


def organization_policy_row(db: Session, organization_id: int) -> OrganizationPolicy | None:
    """The organization's policy row (``organization_id`` is its primary key), or None."""
    return db.execute(
        select(OrganizationPolicy).where(OrganizationPolicy.organization_id == organization_id)
    ).scalar_one_or_none()


def lock_organization_policy_row(db: Session, organization_id: int) -> OrganizationPolicy:
    """The policy row, created with its defaults when absent and locked until the caller commits.

    ``INSERT ... ON CONFLICT DO NOTHING`` then ``SELECT ... FOR UPDATE``: two concurrent patches
    serialize instead of overwriting each other.
    """
    db.execute(
        pg_insert(OrganizationPolicy)
        .values(organization_id=organization_id)
        .on_conflict_do_nothing(index_elements=[OrganizationPolicy.organization_id])
    )
    return db.execute(
        select(OrganizationPolicy)
        .where(OrganizationPolicy.organization_id == organization_id)
        .with_for_update()
    ).scalar_one()
