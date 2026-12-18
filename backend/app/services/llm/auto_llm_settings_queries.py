"""SQL of :mod:`app.services.llm.auto_llm_settings`: the users' own automatic-AI switches."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sqlalchemy.orm import Session

from app.models.prompt import UserSetting


def list_user_values(
    db: Session, user_ids: Collection[int], setting_keys: Collection[str]
) -> list[tuple[int, str, Any]]:
    """``(user_id, setting_key, setting_value)`` of the given keys for any of ``user_ids``, one statement."""
    return [
        (int(uid), str(key), value)
        for uid, key, value in db.query(
            UserSetting.user_id, UserSetting.setting_key, UserSetting.setting_value
        )
        .filter(UserSetting.user_id.in_(user_ids), UserSetting.setting_key.in_(setting_keys))
        .all()
    ]
