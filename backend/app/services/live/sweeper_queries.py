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

from sqlalchemy import String
from sqlalchemy import cast
from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import tuple_
from sqlalchemy import update
from sqlalchemy.sql.elements import ColumnElement

from app.models.live_session import CONTROL_STATES
from app.models.live_session import LiveSession
from app.models.media import MediaFile
from app.services.holds.hold_guard import held_pred
from app.services.live.archive_keys import ARCHIVE_ROOT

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


def claim_unopened(db: Session, session_uuid: uuid_pkg.UUID) -> tuple[int, int] | None:
    """``minted -> abandoned`` for a session the engine refused before it opened.

    Returns:
        ``(session id, media file id)`` when this call claimed it; ``None`` when the session is
        not ``minted`` any more (it opened, or was claimed meanwhile).
    """
    row = db.execute(
        update(LiveSession)
        .where(LiveSession.uuid == session_uuid, LiveSession.state == "minted")
        .values(state="abandoned", end_reason="abandoned")
        .returning(LiveSession.id, LiveSession.media_file_id)
    ).one_or_none()
    return None if row is None else (int(row[0]), int(row[1]))


def release_claim(db: Session, session_id: int, state: str) -> None:
    """Undo :func:`claim_for_discard` after the file could not be removed (retried next tick)."""
    db.execute(
        update(LiveSession)
        .where(LiveSession.id == session_id, LiveSession.state == "abandoned")
        .values(state=state, end_reason=None)
    )


def any_media_file(db: Session) -> bool:
    """Whether any ``media_file`` row exists (the orphan sweep refuses on an empty database)."""
    return bool(db.execute(select(exists().where(MediaFile.id.is_not(None)))).scalar())


def _pending_assembly() -> ColumnElement[bool]:
    """A session over whose recording the assembly has not written yet (nothing may be removed).

    ``ended`` or ``abandoned`` with the file's ``storage_path`` still empty; a revoked end never
    assembles, so it does not count.
    """
    return exists().where(
        LiveSession.media_file_id == MediaFile.id,
        LiveSession.state.in_(("ended", "abandoned")),
        func.coalesce(LiveSession.end_reason, "") != "revoked",
        func.coalesce(MediaFile.storage_path, "") == "",
    )


def _live_session() -> ColumnElement[bool]:
    return exists().where(
        LiveSession.media_file_id == MediaFile.id, LiveSession.state.in_(CONTROL_STATES)
    )


def _files_where(
    db: Session, file_uuids: list[uuid_pkg.UUID], *keep: ColumnElement[bool]
) -> set[uuid_pkg.UUID]:
    rows = db.execute(select(MediaFile.uuid).where(MediaFile.uuid.in_(file_uuids), or_(*keep)))
    return {uuid_pkg.UUID(str(u)) for u in rows.scalars()}


def kept_archive_file_uuids(db: Session, file_uuids: list[uuid_pkg.UUID]) -> set[uuid_pkg.UUID]:
    """Of ``file_uuids``, the files whose ``live/<uuid>/`` archive something still stands behind.

    A file keeps it while a live session of it is ``minted``, ``open`` or ``ending``, while its
    ``storage_path`` is under the prefix (the archive is its recording), while an assembly is
    pending (the object may be written but not yet attached), or while it is held
    (``hold_guard.held_pred``: a hold freezes everything of the file). Served by the unique
    index on ``media_file.uuid`` and ``live_session.media_file_id``'s unique index.
    """
    if not file_uuids:
        return set()
    prefix = func.concat(f"{ARCHIVE_ROOT}/", cast(MediaFile.uuid, String), "/%")
    return _files_where(
        db,
        file_uuids,
        MediaFile.storage_path.like(prefix),
        _live_session(),
        _pending_assembly(),
        held_pred(),
    )


def kept_parts_file_uuids(db: Session, file_uuids: list[uuid_pkg.UUID]) -> set[uuid_pkg.UUID]:
    """Of ``file_uuids``, the files whose ``live-parts/<uuid>/`` segments something still needs.

    The parts are transient: kept while the engine may still write them (a live session),
    while an assembly is pending, or while the file is held. Once the recording is attached
    they are removable, even though the file's ``storage_path`` is under ``live/``.
    """
    if not file_uuids:
        return set()
    return _files_where(db, file_uuids, _live_session(), _pending_assembly(), held_pred())
