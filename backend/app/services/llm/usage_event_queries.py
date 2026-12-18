"""Reads of ``usage_event`` rows for the LLM usage views and the owner of a run's file."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import Row
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.usage_event import UsageEvent
from app.utils.db_helpers import org_stamp_is


def file_owner(db: Session, file_id: int) -> tuple[int | None, int | None]:
    """``(user_id, organization_id)`` of the media file, ``(None, None)`` when it is gone."""
    row = (
        db.query(MediaFile.user_id, MediaFile.organization_id)
        .filter(MediaFile.id == file_id)
        .first()
    )
    if row is None:
        return None, None
    return row[0], row[1]


def user_events_since(
    db: Session, user_id: int, organization_id: int | None, since: datetime
) -> list[UsageEvent]:
    """Every usage event of ``user_id`` in the active tenant created at or after ``since``."""
    return (
        db.query(UsageEvent)
        .filter(
            UsageEvent.user_id == user_id,
            org_stamp_is(UsageEvent.organization_id, organization_id),
            UsageEvent.created_at >= since,
        )
        .all()
    )


def daily_token_totals(
    db: Session,
    user_id: int,
    organization_id: int | None,
    since: datetime,
    event_types: Collection[str],
) -> list[Row[Any]]:
    """``(day, event_type, summed quantity, event count)`` rows for the given event types, by day."""
    day = func.date_trunc("day", UsageEvent.created_at).label("day")
    rows: list[Row[Any]] = (
        db.query(
            day, UsageEvent.event_type, func.sum(UsageEvent.quantity), func.count(UsageEvent.id)
        )
        .filter(
            UsageEvent.user_id == user_id,
            org_stamp_is(UsageEvent.organization_id, organization_id),
            UsageEvent.event_type.in_(event_types),
            UsageEvent.created_at >= since,
        )
        .group_by(day, UsageEvent.event_type)
        .order_by(day)
        .all()
    )
    return rows
