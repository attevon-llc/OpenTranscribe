"""SQL the privacy settings layer needs: the stored values and the retention function (#1132).

The repository layer of ``settings_registry`` and ``settings_linked``: helpers take the session
first, never commit. Plans are pinned by ``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy import text

from app.models.system_settings import SystemSettings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def stored_values(db: Session, keys: Collection[str]) -> dict[str, str | None]:
    """The stored ``value`` of each of ``keys`` that has a row (``system_settings.key`` is unique)."""
    rows = db.execute(
        select(SystemSettings.key, SystemSettings.value).where(SystemSettings.key.in_(list(keys)))
    ).all()
    return {str(k): (None if v is None else str(v)) for k, v in rows}


def legal_acceptance_retention_days(db: Session) -> int:
    """The v451 database function's answer: the one place the default and the floor apply."""
    return int(db.execute(text("SELECT legal_acceptance_retention_days()")).scalar_one())
