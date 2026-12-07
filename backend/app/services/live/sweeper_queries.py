"""The sweeper's statements over ``live_session`` (the repository layer).

``ix_live_session_state_heartbeat`` on ``(state, last_heartbeat_at, id)`` serves the page read in
keyset order. A minted row starts with ``last_heartbeat_at = created_at``, so one column says
"no sign of life since" for every state. Nothing here commits.
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import tuple_
from sqlalchemy import update

from app.models.live_session import LiveSession

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

#: A page of candidates; the sweep as a whole is bounded by its own batch size.
PAGE_SIZE = 25


@dataclass(frozen=True)
class StaleSession:
    """One candidate, as plain data (nothing lazy escapes the session that read it)."""

    id: int
    uuid: uuid_pkg.UUID
    media_file_id: int
    last_heartbeat_at: datetime
    archive_key: str | None


def stale_page(
    db: Session,
    state: str,
    cutoff: datetime,
    after: tuple[datetime, int] | None,
    limit: int = PAGE_SIZE,
) -> list[StaleSession]:
    """Sessions of ``state`` with no sign of life since ``cutoff``, after the cursor.

    Keyset paging on ``(last_heartbeat_at, id)``: never ``OFFSET``.
    """
    query = (
        select(
            LiveSession.id,
            LiveSession.uuid,
            LiveSession.media_file_id,
            LiveSession.last_heartbeat_at,
            LiveSession.archive["object_key"].astext,
        )
        .where(LiveSession.state == state, LiveSession.last_heartbeat_at < cutoff)
        .order_by(LiveSession.last_heartbeat_at, LiveSession.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(
            tuple_(LiveSession.last_heartbeat_at, LiveSession.id)
            > tuple_(literal(after[0]), literal(after[1]))
        )
    return [StaleSession(*row) for row in db.execute(query)]


def lock_if_stale(db: Session, session_id: int, state: str, cutoff: datetime) -> LiveSession | None:
    """The row locked ``FOR UPDATE SKIP LOCKED`` when it is still ``state`` and still stale.

    ``None`` when a heartbeat touched it since the page was read, it moved on, or another
    transaction holds it (that one is already ending it).
    """
    return db.execute(
        select(LiveSession)
        .where(
            LiveSession.id == session_id,
            LiveSession.state == state,
            LiveSession.last_heartbeat_at < cutoff,
        )
        .with_for_update(skip_locked=True)
    ).scalar_one_or_none()


def claim_for_discard(db: Session, session_id: int, state: str, cutoff: datetime) -> bool:
    """``state -> abandoned`` for a session whose file will be removed; one atomic statement.

    Returns:
        Whether this call claimed the row (``False``: it was touched or claimed meanwhile).
    """
    result = db.execute(
        update(LiveSession)
        .where(
            LiveSession.id == session_id,
            LiveSession.state == state,
            LiveSession.last_heartbeat_at < cutoff,
        )
        .values(state="abandoned", end_reason="abandoned")
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


def release_claim(db: Session, session_id: int, state: str) -> None:
    """Undo :func:`claim_for_discard` after the file could not be removed (retried next tick)."""
    db.execute(
        update(LiveSession)
        .where(LiveSession.id == session_id, LiveSession.state == "abandoned")
        .values(state=state, end_reason=None)
    )
