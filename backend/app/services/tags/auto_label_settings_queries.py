"""The ``user_setting`` reads behind the auto-label settings (``auto_label_settings``)."""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.models.prompt import UserSetting


def settings_by_key(db: Session, user_id: int, keys: Collection[str]) -> dict[str, UserSetting]:
    """The user's setting rows for these keys, by key (a missing key is absent)."""
    rows = (
        db.query(UserSetting)
        .filter(UserSetting.user_id == user_id, UserSetting.setting_key.in_(list(keys)))
        .all()
    )
    return {row.setting_key: row for row in rows}
