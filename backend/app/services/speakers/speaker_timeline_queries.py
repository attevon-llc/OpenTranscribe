"""Speaker-turn aggregate behind ``GET /api/files/{file_uuid}/speaker-timeline``.

One statement: gaps-and-islands over the file's segments with window functions
(PostgreSQL docs, "Window Functions" tutorial and ``sqlalchemy.func`` window support in the
SQLAlchemy 2.0 ORM Querying Guide). It filters on ``media_file_id`` and reads in ``start_time``
order, the access path of ``uq_transcript_segment_content``, so the cost follows this file's
segments and nothing else. Plain ``Session`` helper; it never commits.
"""

from __future__ import annotations

from typing import NamedTuple
from uuid import UUID

from sqlalchemy import Select
from sqlalchemy import case
from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment

#: A gap shorter than this joins two segments of one speaker into one turn.
TURN_MERGE_GAP_S = 0.5
#: Most turns one response carries; the answer says when it was cut.
MAX_TIMELINE_TURNS = 20_000


class TurnRow(NamedTuple):
    """One merged turn: the speaker's public id and its time span in seconds."""

    speaker_uuid: UUID
    start_s: float
    end_s: float


def turns_statement(file_id: int, *, limit: int) -> Select:
    """The merged-turns statement for one file, ordered by turn start, at most ``limit`` rows."""
    seg = TranscriptSegment
    # Latest end among this speaker's earlier segments, so overlapping segments never open a
    # new turn; NULL on a speaker's first segment.
    prev_end = func.max(seg.end_time).over(
        partition_by=seg.speaker_id,
        order_by=(seg.start_time, seg.id),
        rows=(None, -1),
    )
    base = (
        select(
            seg.id.label("id"),
            seg.speaker_id.label("speaker_id"),
            seg.start_time.label("start_time"),
            seg.end_time.label("end_time"),
            prev_end.label("prev_end"),
        )
        .where(seg.media_file_id == file_id, seg.speaker_id.is_not(None))
        .subquery("seg")
    )
    opens_turn = case(
        (
            (base.c.prev_end.is_(None)) | (base.c.start_time - base.c.prev_end >= TURN_MERGE_GAP_S),
            1,
        ),
        else_=0,
    )
    numbered = select(
        base.c.speaker_id,
        base.c.start_time,
        base.c.end_time,
        func.sum(opens_turn)
        .over(
            partition_by=base.c.speaker_id,
            order_by=(base.c.start_time, base.c.id),
            rows=(None, 0),
        )
        .label("turn_no"),
    ).subquery("numbered")
    turn_start = func.min(numbered.c.start_time).label("turn_start")
    return (
        select(Speaker.uuid, turn_start, func.max(numbered.c.end_time).label("turn_end"))
        .select_from(numbered)
        .join(Speaker, Speaker.id == numbered.c.speaker_id)
        .group_by(Speaker.uuid, numbered.c.speaker_id, numbered.c.turn_no)
        .order_by(turn_start, Speaker.uuid)
        .limit(limit)
    )


def merged_turns(db: Session, file_id: int, *, limit: int = MAX_TIMELINE_TURNS) -> list[TurnRow]:
    """The file's merged speaker turns in time order, at most ``limit`` of them."""
    rows = db.execute(turns_statement(file_id, limit=limit)).all()
    return [TurnRow(r[0], float(r[1]), float(r[2])) for r in rows]
