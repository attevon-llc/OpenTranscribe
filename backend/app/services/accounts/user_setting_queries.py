"""Reads and writes of per-user key/value settings (``UserSetting`` rows).

Every function takes the request's ``Session`` and plain arguments, and none commits: the
caller keeps the transaction boundary it had when these queries lived in the router.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from collections.abc import Mapping
from collections.abc import Sequence
from typing import Any
from typing import cast

from sqlalchemy import Table
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.prompt import UserSetting
from app.models.user import User
from app.services.access.tenant_sharing import owner_in_tenant


def find_user_setting(db: Session, user_id: int, setting_key: str) -> UserSetting | None:
    """The user's row for ``setting_key``, or ``None``."""
    return (
        db.query(UserSetting)
        .filter(UserSetting.user_id == user_id, UserSetting.setting_key == setting_key)
        .first()
    )


def list_user_settings(
    db: Session, user_id: int, setting_keys: Sequence[str] | None = None
) -> list[UserSetting]:
    """The user's rows, restricted to ``setting_keys`` when given."""
    query = db.query(UserSetting).filter(UserSetting.user_id == user_id)
    if setting_keys is not None:
        query = query.filter(UserSetting.setting_key.in_(setting_keys))
    return query.all()


def user_setting_values(db: Session, user_id: int, setting_keys: Sequence[str]) -> dict[str, str]:
    """``key -> value`` for the user's rows among ``setting_keys``, skipping empty values."""
    rows = (
        db.query(UserSetting.setting_key, UserSetting.setting_value)
        .filter(UserSetting.user_id == user_id, UserSetting.setting_key.in_(setting_keys))
        .all()
    )
    return {str(key): str(value) for key, value in rows if value}


def _stored(value: Any) -> str:
    """A setting as it is stored: a bool is ``"true"``/``"false"``, anything else ``str(value)``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def upsert_user_settings(db: Session, user_id: int, values: Mapping[str, Any]) -> None:
    """Insert or update several of the user's settings in one statement.

    ``INSERT ... ON CONFLICT (user_id, setting_key) DO UPDATE`` against the unique constraint
    ``user_setting_user_id_setting_key_key`` (PostgreSQL docs, INSERT, "ON CONFLICT Clause";
    SQLAlchemy 2.0, ``postgresql.insert().on_conflict_do_update``): one round trip however many
    keys, and two concurrent saves of the same key cannot both insert and fail on the constraint,
    which the old read-then-write per key allowed. ``updated_at`` is set here because the ORM's
    ``onupdate`` does not run for a Core statement. Nothing commits. The statement does not touch
    ORM objects already loaded; callers read the settings back after their commit.
    """
    if not values:
        return
    table = cast(Table, UserSetting.__table__)
    statement = pg_insert(table).values(
        [
            {"user_id": user_id, "setting_key": key, "setting_value": _stored(value)}
            for key, value in values.items()
        ]
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[table.c.user_id, table.c.setting_key],
            set_={"setting_value": statement.excluded.setting_value, "updated_at": func.now()},
        )
    )


def upsert_user_setting(db: Session, user_id: int, setting_key: str, setting_value: Any) -> None:
    """Insert or update one setting (:func:`upsert_user_settings` with one key)."""
    upsert_user_settings(db, user_id, {setting_key: setting_value})


def delete_user_settings(db: Session, user_id: int, setting_keys: Sequence[str]) -> int:
    """Bulk-delete the user's rows among ``setting_keys``; returns how many went."""
    return int(
        db.query(UserSetting)
        .filter(UserSetting.user_id == user_id, UserSetting.setting_key.in_(setting_keys))
        .delete(synchronize_session=False)
    )


def list_settings_holding_value(
    db: Session, setting_key: str, setting_values: Collection[str]
) -> list[UserSetting]:
    """Every user's row for ``setting_key`` whose value is one of ``setting_values``."""
    return (
        db.query(UserSetting)
        .filter(
            UserSetting.setting_key == setting_key, UserSetting.setting_value.in_(setting_values)
        )
        .all()
    )


def list_user_settings_with_value(
    db: Session, user_ids: Collection[int], setting_key: str, setting_value: str
) -> list[UserSetting]:
    """Rows of ``setting_key`` equal to ``setting_value`` among the given users."""
    return (
        db.query(UserSetting)
        .filter(
            UserSetting.user_id.in_(user_ids),
            UserSetting.setting_key == setting_key,
            UserSetting.setting_value == setting_value,
        )
        .all()
    )


def delete_settings_holding_value(
    db: Session, setting_key: str, setting_value: str, *, exclude_user_id: int | None = None
) -> None:
    """Bulk-delete every user's ``setting_key`` row equal to ``setting_value``.

    ``exclude_user_id`` spares that one user's row.
    """
    query = db.query(UserSetting).filter(
        UserSetting.setting_key == setting_key,
        UserSetting.setting_value == setting_value,
    )
    if exclude_user_id is not None:
        query = query.filter(UserSetting.user_id != exclude_user_id)
    query.delete(synchronize_session=False)


def list_user_ids_holding_value(
    db: Session, setting_key: str, setting_value: str, *, exclude_user_id: int | None = None
) -> list[int]:
    """Ids of the users whose ``setting_key`` equals ``setting_value``, sparing ``exclude_user_id``."""
    query = db.query(UserSetting.user_id).filter(
        UserSetting.setting_key == setting_key, UserSetting.setting_value == setting_value
    )
    if exclude_user_id is not None:
        query = query.filter(UserSetting.user_id != exclude_user_id)
    return [int(row[0]) for row in query.all()]


def users_by_id(db: Session, user_ids: Collection[int]) -> dict[int, User]:
    """``id -> User`` for the given ids; an empty collection issues no query."""
    if not user_ids:
        return {}
    return {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()}


def user_id_by_uuid(db: Session, user_uuid: uuid.UUID) -> int | None:
    """The integer key of the user with this public ``uuid``, or ``None``."""
    return db.scalars(select(User.id).where(User.uuid == user_uuid)).first()


def list_user_settings_for_users(
    db: Session, user_ids: Collection[int], setting_key: str
) -> list[UserSetting]:
    """The ``setting_key`` rows belonging to any of ``user_ids``."""
    return (
        db.query(UserSetting)
        .filter(UserSetting.setting_key == setting_key, UserSetting.user_id.in_(user_ids))
        .all()
    )


def list_shared_org_context_flags(
    db: Session, excluding_user_id: int, org_id: int | None
) -> list[UserSetting]:
    """Shared-organization-context flags of other users inside the tenant ``org_id``."""
    return (
        db.query(UserSetting)
        .filter(
            UserSetting.setting_key == "org_context_is_shared",
            UserSetting.setting_value == "true",
            UserSetting.user_id != excluding_user_id,
            owner_in_tenant(UserSetting.user_id, org_id),
        )
        .all()
    )


def find_shared_org_context_flag(
    db: Session, owner_user_id: int, org_id: int | None
) -> UserSetting | None:
    """``owner_user_id``'s shared-context flag when that user is inside tenant ``org_id``."""
    return (
        db.query(UserSetting)
        .filter(
            UserSetting.user_id == owner_user_id,
            UserSetting.setting_key == "org_context_is_shared",
            UserSetting.setting_value == "true",
            owner_in_tenant(UserSetting.user_id, org_id),
        )
        .first()
    )
