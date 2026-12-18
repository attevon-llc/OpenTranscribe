"""``system_settings`` (and per-user ``user_setting``) statements: the repository layer.

Value reads with a coded default belong to ``system_settings_service``, which calls these.
``find_system_setting`` is for callers that need the ORM row itself (to update it, or to delete
the override). Nothing here commits: the caller keeps the transaction boundary it had. Every
lookup is by ``system_settings.key``, which its unique index serves
(``tests/unit/settings_sources/test_system_setting_query_plans.py``).
"""

from __future__ import annotations

from collections.abc import Collection
from collections.abc import Mapping
from typing import Any

from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models.prompt import UserSetting
from app.models.system_settings import SystemSettings


def find_system_setting(db: Session, key: str) -> SystemSettings | None:
    """The deployment-wide setting row stored under ``key``, or ``None``."""
    return db.query(SystemSettings).filter(SystemSettings.key == key).first()


def setting_values(db: Session, keys: Collection[str]) -> dict[str, str | None]:
    """``{key: value}`` for the keys that have a row, in one statement."""
    rows = db.execute(
        select(SystemSettings.key, SystemSettings.value).where(SystemSettings.key.in_(list(keys)))
    ).all()
    return {str(key): (str(value) if value is not None else None) for key, value in rows}


def upsert_setting(db: Session, key: str, value: str, description: str | None) -> SystemSettings:
    """Write ``key`` in one statement and return its row (not committed).

    ``INSERT ... ON CONFLICT (key) DO UPDATE`` (PostgreSQL docs, INSERT, "ON CONFLICT
    Clause"): a concurrent first write of the same key waits for the other and then updates,
    where a read-then-insert failed the second writer on the unique index. Last writer wins.
    A ``None`` description keeps the stored one.
    """
    insert_stmt = pg_insert(SystemSettings).values(
        key=key, value=value, description=description, updated_at=func.now()
    )
    changes: dict[str, Any] = {"value": insert_stmt.excluded.value, "updated_at": func.now()}
    if description is not None:
        changes["description"] = insert_stmt.excluded.description
    db.execute(insert_stmt.on_conflict_do_update(index_elements=[SystemSettings.key], set_=changes))
    return db.execute(select(SystemSettings).where(SystemSettings.key == key)).scalar_one()


def insert_setting_if_absent(
    db: Session, key: str, value: str, description: str | None
) -> str | None:
    """Create ``key`` only when no row holds it; return the stored value either way.

    ``ON CONFLICT (key) DO NOTHING``: a concurrent writer of the same key inserts nothing, and
    the value returned is whichever writer's row won. Not committed.
    """
    db.execute(
        pg_insert(SystemSettings)
        .values(key=key, value=value, description=description)
        .on_conflict_do_nothing(index_elements=[SystemSettings.key])
    )
    stored: str | None = db.execute(
        select(SystemSettings.value).where(SystemSettings.key == key)
    ).scalar_one_or_none()
    return stored


def upsert_settings(db: Session, updates: Mapping[str, tuple[str, str | None]]) -> None:
    """Write several ``{key: (value, description)}`` rows in one statement (not committed).

    A ``None`` description keeps the stored one.
    """
    if not updates:
        return
    insert_stmt = pg_insert(SystemSettings).values(
        [
            {"key": key, "value": value, "description": description, "updated_at": func.now()}
            for key, (value, description) in updates.items()
        ]
    )
    db.execute(
        insert_stmt.on_conflict_do_update(
            index_elements=[SystemSettings.key],
            set_={
                "value": insert_stmt.excluded.value,
                "description": func.coalesce(
                    insert_stmt.excluded.description, SystemSettings.description
                ),
                "updated_at": func.now(),
            },
        )
    )


def delete_setting(db: Session, key: str) -> bool:
    """Remove the row of ``key`` (not committed). True when a row was removed."""
    result = db.execute(delete(SystemSettings).where(SystemSettings.key == key))
    return bool(getattr(result, "rowcount", 0))


def user_setting_values(db: Session, user_id: int, keys: Collection[str]) -> dict[str, str | None]:
    """``{setting_key: value}`` of one user's rows among ``keys``, in one statement."""
    rows = db.execute(
        select(UserSetting.setting_key, UserSetting.setting_value).where(
            UserSetting.user_id == user_id, UserSetting.setting_key.in_(list(keys))
        )
    ).all()
    return {str(key): value for key, value in rows}
