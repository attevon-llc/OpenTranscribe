"""Statements behind the YouTube ingestion policy: which ``youtube.*`` settings are stored.

Every function takes the caller's ``Session`` first; none commits.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.models.system_settings import SystemSettings


def stored_setting_keys(db: Session, keys: Collection[str]) -> set[str]:
    """Which of ``keys`` already have a stored ``SystemSettings`` row, in one statement."""
    rows = db.query(SystemSettings.key).filter(SystemSettings.key.in_(keys)).all()
    return {row[0] for row in rows}
