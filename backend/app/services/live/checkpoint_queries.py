"""Every statement over ``live_session_checkpoint`` (the repository layer).

``uq_live_session_checkpoint_seq`` on ``(live_session_id, seq)`` serves all three: the insert's
conflict target, and the keyset read in ``seq`` order. Every read names one session, so ``seq``
alone is a total order there: a trailing ``id`` key adds nothing and costs an Incremental Sort the
index order would otherwise make unnecessary. Nothing here commits.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from app.models.live_session import CONTROL_STATES
from app.models.live_session import LiveSession
from app.models.live_session import LiveSessionCheckpoint

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

#: Checkpoints read per page when a draft is built.
PAGE_SIZE = 100


def insert_checkpoint(db: Session, live_session_id: int, seq: int, payload: dict[str, Any]) -> bool:
    """Store one checkpoint; a ``seq`` already stored is left as it is.

    Returns:
        Whether a row was inserted (``False`` for a retried call).
    """
    result = db.execute(
        insert(LiveSessionCheckpoint)
        .values(live_session_id=live_session_id, seq=seq, payload=payload)
        .on_conflict_do_nothing(constraint="uq_live_session_checkpoint_seq")
    )
    return int(getattr(result, "rowcount", 0) or 0) > 0


def record_progress(
    db: Session, session_uuid: uuid_pkg.UUID, seq: int, archive: dict[str, Any] | None
) -> None:
    """Raise ``checkpoint_seq`` to ``seq`` and keep the archive the engine last reported.

    A checkpoint of a session already past ``ending`` changes nothing.
    """
    values: dict[str, Any] = {
        "checkpoint_seq": func.greatest(LiveSession.checkpoint_seq, seq),
    }
    if archive is not None:
        values["archive"] = archive
    db.execute(
        update(LiveSession)
        .where(LiveSession.uuid == session_uuid, LiveSession.state.in_(CONTROL_STATES))
        .values(**values)
    )


def last_checkpoint(db: Session, live_session_id: int) -> LiveSessionCheckpoint | None:
    """The newest checkpoint of a session (the unique index read backwards), or ``None``."""
    return db.execute(
        select(LiveSessionCheckpoint)
        .where(LiveSessionCheckpoint.live_session_id == live_session_id)
        .order_by(LiveSessionCheckpoint.seq.desc())
        .limit(1)
    ).scalar_one_or_none()


def checkpoints_after(
    db: Session, live_session_id: int, after_seq: int, limit: int | None = None
) -> list[LiveSessionCheckpoint]:
    """The next ``limit`` checkpoints of a session with ``seq`` greater than ``after_seq``."""
    return list(
        db.execute(
            select(LiveSessionCheckpoint)
            .where(
                LiveSessionCheckpoint.live_session_id == live_session_id,
                LiveSessionCheckpoint.seq > after_seq,
            )
            .order_by(LiveSessionCheckpoint.seq)
            .limit(PAGE_SIZE if limit is None else limit)
        ).scalars()
    )
