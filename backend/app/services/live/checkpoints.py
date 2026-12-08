"""The engine's 30-second checkpoints of a live session (the v0.8.0 live transcription design notes).

A checkpoint carries the final segments the engine produced since the previous one and the state
of its multipart archive. The API keeps them so a session whose engine died can still become a
file: the sweeper builds the draft from them. The ``(session, seq)`` pair is unique, so a retried
call is stored once.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from app.models.live_session import CONTROL_STATES
from app.services.live import checkpoint_queries as cq
from app.services.live import session_queries as q
from app.services.live.draft import DraftSegment
from app.services.live.draft import segment_from_json
from app.services.live.draft import segment_to_json

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

#: ``live_session_checkpoint.seq`` is a 32-bit column.
MAX_SEQ = 2**31 - 1
#: One checkpoint is 30 s of speech; this is far above any real one and bounds the row.
MAX_SEGMENTS = 2000
#: S3 allows at most 10 000 parts in one upload.
MAX_ARCHIVE_PARTS = 10_000


class InvalidCheckpointError(ValueError):
    """A checkpoint is outside the bounds the API stores."""


@dataclass(frozen=True)
class Checkpoint:
    """One checkpoint as the engine sent it."""

    seq: int
    duration_s: float
    segments: tuple[DraftSegment, ...]
    archive: dict[str, Any] | None


def check_bounds(checkpoint: Checkpoint) -> None:
    """Refuse a checkpoint that cannot be stored.

    Raises:
        InvalidCheckpointError: ``seq`` is not in ``1..MAX_SEQ``, or a list is over its bound.
    """
    if not 1 <= checkpoint.seq <= MAX_SEQ:
        raise InvalidCheckpointError("checkpoint seq out of range")
    if len(checkpoint.segments) > MAX_SEGMENTS:
        raise InvalidCheckpointError("too many segments in one checkpoint")
    if checkpoint.archive is not None and len(checkpoint.archive["parts"]) > MAX_ARCHIVE_PARTS:
        raise InvalidCheckpointError("too many archive parts")


def record_checkpoint(
    db: Session, session_uuid: str, checkpoint: Checkpoint, now: datetime | None = None
) -> bool:
    """Store a checkpoint and count it as a sign of life; the caller commits.

    Returns:
        ``True`` when this call stored the checkpoint, ``False`` for a repeat of a stored
        ``seq`` (nothing changes then).
    """
    check_bounds(checkpoint)
    parsed = uuid_pkg.UUID(session_uuid)
    row = q.get_session_by_uuid_in_states(db, parsed, CONTROL_STATES)
    if row is None:
        return False
    stored = cq.insert_checkpoint(
        db,
        int(row.id),
        checkpoint.seq,
        {
            "duration_s": checkpoint.duration_s,
            "segments": [segment_to_json(s) for s in checkpoint.segments],
        },
    )
    q.mark_open(db, parsed, now or datetime.now(UTC))
    if stored:
        cq.record_progress(db, parsed, checkpoint.seq, checkpoint.archive)
    return stored


def stored_segments(db: Session, live_session_id: int) -> Iterator[DraftSegment]:
    """Every segment the checkpoints of a session hold, a page of checkpoints at a time."""
    after = 0
    while page := cq.checkpoints_after(db, live_session_id, after):
        for row in page:
            yield from (segment_from_json(s) for s in row.payload["segments"])
        after = int(page[-1].seq)


def last_duration_s(db: Session, live_session_id: int) -> float:
    """The session length the newest checkpoint reported, ``0.0`` with none."""
    newest = cq.last_checkpoint(db, live_session_id)
    return 0.0 if newest is None else float(newest.payload["duration_s"])


def has_checkpoints(db: Session, live_session_id: int) -> bool:
    """Whether any checkpoint of the session is stored."""
    return cq.last_checkpoint(db, live_session_id) is not None
