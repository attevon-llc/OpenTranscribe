"""Typed reads of one privacy setting (issue #1132): the registry returns a union, callers want an int."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.services.privacy.settings_registry import read_privacy_settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def int_setting(db: Session, key: str) -> int:
    """The effective value of an integer ``privacy.*`` setting (coded default, bounds applied).

    Raises:
        TypeError: ``key`` is not an integer setting, a programming error.
    """
    value = read_privacy_settings(db).get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{key} is not an integer setting")
    return value
