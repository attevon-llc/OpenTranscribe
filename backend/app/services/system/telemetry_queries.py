"""Statements behind the anonymous usage report: a file count and the report's own settings rows.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime

from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.system_settings import SystemSettings


def files_uploaded_since(db: Session, since: datetime) -> int:
    """How many files were uploaded at or after ``since``."""
    count = db.execute(
        select(func.count(MediaFile.id)).where(MediaFile.upload_time >= since)
    ).scalar_one()
    return int(count or 0)


def delete_settings(db: Session, keys: Collection[str]) -> None:
    """Delete the ``system_settings`` rows stored under ``keys`` (not committed)."""
    db.execute(
        delete(SystemSettings)
        .where(SystemSettings.key.in_(list(keys)))
        .execution_options(synchronize_session=False)
    )
