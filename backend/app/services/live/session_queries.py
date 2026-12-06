"""Every statement over ``live_session`` and the live ``media_file`` (the repository layer).

Each query names the index it uses; ``tests/unit/test_live_session_query_plans.py`` reads the
plans. Nothing here commits: the caller owns the transaction.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update

from app.models.live_session import CONTROL_STATES
from app.models.live_session import LiveSession
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.organization import Organization
from app.models.user import User

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def _parse_uuid(value: str | uuid_pkg.UUID) -> uuid_pkg.UUID | None:
    if isinstance(value, uuid_pkg.UUID):
        return value
    try:
        return uuid_pkg.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return None


def lock_user_for_session_creation(db: Session, user_id: int) -> None:
    """Serialise one user's session creation (``FOR NO KEY UPDATE`` on the user row).

    The per-user cap is count-then-insert; without this two concurrent requests both see the
    count below the cap. The lock is held until the caller's transaction ends. ``key_share``
    asks for ``NO KEY UPDATE``, which conflicts with itself but not with the ``FOR KEY SHARE``
    every insert referencing the user takes, so the user's uploads are not held up.
    """
    db.execute(select(User.id).where(User.id == user_id).with_for_update(key_share=True))


def count_unfinished_sessions(db: Session, user_id: int) -> int:
    """Sessions of this user that are still being made (``ix_live_session_user_state``)."""
    return int(
        db.execute(
            select(func.count())
            .select_from(LiveSession)
            .where(LiveSession.user_id == user_id, LiveSession.state.in_(CONTROL_STATES))
        ).scalar_one()
    )


def create_live_file(
    db: Session,
    *,
    user_id: int,
    organization_id: int | None,
    title: str,
) -> MediaFile:
    """Insert the recording the session will become, in ``PROCESSING`` and ``live``.

    The storage path, size and duration are written when the session ends. ``PROCESSING``
    because the transcript is being produced; stuck-file recovery skips it through
    :func:`app.models.media.exclude_open_live_files`.
    """
    media_file = MediaFile(
        user_id=user_id,
        organization_id=organization_id,
        filename=title[:255],
        title=title,
        storage_path="",
        file_size=0,
        content_type="audio/wav",
        status=FileStatus.PROCESSING,
        live=True,
        is_public=False,
    )
    db.add(media_file)
    db.flush()
    return media_file


def create_session(
    db: Session,
    *,
    media_file_id: int,
    user_id: int,
    organization_id: int | None,
    engine_id: str,
    language: str,
    engine_requested: str,
    engine_resolved: str,
) -> LiveSession:
    """Insert the session row in state ``minted``."""
    row = LiveSession(
        media_file_id=media_file_id,
        user_id=user_id,
        organization_id=organization_id,
        engine_id=engine_id,
        language=language,
        engine_requested=engine_requested,
        engine_resolved=engine_resolved,
    )
    db.add(row)
    db.flush()
    return row


def get_session_by_uuid_in_states(
    db: Session, session_uuid: str | uuid_pkg.UUID, states: Iterable[str]
) -> LiveSession | None:
    """A session by its public id, only when it is in one of ``states`` (``uq`` on ``uuid``)."""
    parsed = _parse_uuid(session_uuid)
    if parsed is None:
        return None
    return db.execute(
        select(LiveSession).where(LiveSession.uuid == parsed, LiveSession.state.in_(list(states)))
    ).scalar_one_or_none()


def get_owned_session(
    db: Session, user_id: int, session_uuid: str | uuid_pkg.UUID
) -> LiveSession | None:
    """The caller's own session, or ``None`` (also for another user's: no existence oracle)."""
    parsed = _parse_uuid(session_uuid)
    if parsed is None:
        return None
    return db.execute(
        select(LiveSession).where(LiveSession.uuid == parsed, LiveSession.user_id == user_id)
    ).scalar_one_or_none()


def get_status_row(
    db: Session, user_id: int, session_uuid: str | uuid_pkg.UUID
) -> tuple[LiveSession, uuid_pkg.UUID, float | None] | None:
    """The caller's session with its file's uuid and duration, in one statement."""
    parsed = _parse_uuid(session_uuid)
    if parsed is None:
        return None
    row = db.execute(
        select(LiveSession, MediaFile.uuid, MediaFile.duration)
        .join(MediaFile, MediaFile.id == LiveSession.media_file_id)
        .where(LiveSession.uuid == parsed, LiveSession.user_id == user_id)
    ).first()
    return None if row is None else (row[0], row[1], row[2])


def file_uuid_of(db: Session, media_file_id: int) -> uuid_pkg.UUID:
    """The public id of a session's file."""
    return db.execute(select(MediaFile.uuid).where(MediaFile.id == media_file_id)).scalar_one()


def mark_open(db: Session, session_uuid: uuid_pkg.UUID, now: datetime) -> bool:
    """``minted -> open`` on the engine's first heartbeat; a later heartbeat only touches it.

    Returns:
        Whether a row was in ``minted`` or ``open``.
    """
    result = db.execute(
        update(LiveSession)
        .where(LiveSession.uuid == session_uuid, LiveSession.state.in_(("minted", "open")))
        .values(
            state="open",
            opened_at=func.coalesce(LiveSession.opened_at, now),
            last_heartbeat_at=now,
        )
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


def mark_ending(db: Session, session_uuid: uuid_pkg.UUID, reason: str) -> bool:
    """``minted | open -> ending`` with the reason the session ends.

    Returns:
        Whether a row moved (a repeated call, or a session already past ``open``, is ``False``).
    """
    result = db.execute(
        update(LiveSession)
        .where(LiveSession.uuid == session_uuid, LiveSession.state.in_(("minted", "open")))
        .values(state="ending", end_reason=reason)
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


def organization_uuid_of(db: Session, organization_id: int) -> uuid_pkg.UUID | None:
    """The public id of an organization, for the token's ``org`` claim."""
    return db.execute(
        select(Organization.uuid).where(Organization.id == organization_id)
    ).scalar_one_or_none()
