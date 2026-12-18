"""The reads and the one write of the segment re-alignment, each one statement, no commit."""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

# "The segment has no word timings" is ``(words IS NULL OR words = 'null'::jsonb)`` in both
# statements below. ``transcript_segment.words`` is a JSONB column without ``none_as_null``, so
# the ORM's ``segment.words = None`` (the edit that clears them) stores a JSON ``null``, not SQL
# NULL; rows of both kinds exist and both mean "cleared". ``[]`` is the "not re-aligned" marker
# and is NOT cleared.


@dataclass(frozen=True)
class Target:
    """A segment whose edit cleared its word timings, with where its audio is."""

    segment_id: int
    text: str
    start_s: float
    end_s: float
    words_cleared: bool
    storage_path: str
    audio_stream_index: int | None
    language: str


def read_target(db: Session, segment_uuid: str) -> Target | None:
    """The segment and its file's audio location, or ``None`` when either is gone."""
    row = db.execute(
        text(
            "SELECT s.id, s.text, s.start_time, s.end_time, "
            "(s.words IS NULL OR s.words = 'null'::jsonb), "
            "f.storage_path, f.audio_stream_index, f.language "
            "FROM transcript_segment s JOIN media_file f ON f.id = s.media_file_id "
            "WHERE s.uuid = :uuid"
        ),
        {"uuid": segment_uuid},
    ).first()
    if row is None:
        return None
    return Target(
        int(row[0]),
        str(row[1]),
        float(row[2]),
        float(row[3]),
        bool(row[4]),
        str(row[5] or ""),
        int(row[6]) if row[6] is not None else None,
        str(row[7] or ""),
    )


def write_words(db: Session, target: Target, words: list[dict[str, object]]) -> bool:
    """Store ``words`` when the segment still reads ``target.text`` and has none.

    The guard makes a late task harmless: a newer edit changed the text (its own task re-aligns
    it), and a segment that already holds timings keeps them. ``True`` when a row was written.
    """
    result = db.execute(
        text(
            "UPDATE transcript_segment SET words = CAST(:words AS jsonb) "
            "WHERE id = :id AND text = :text AND (words IS NULL OR words = 'null'::jsonb)"
        ),
        {"id": target.segment_id, "text": target.text, "words": json.dumps(words)},
    )
    return bool(getattr(result, "rowcount", 0))
