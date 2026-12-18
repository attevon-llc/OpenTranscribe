"""Speaker timeline for the file view: who spoke when, in the shape the minimap draws.

Pure assembly over :func:`app.services.speakers.speaker_timeline_queries.merged_turns`; no FastAPI import.
Speakers are numbered by first appearance (ordinal 0 is whoever speaks first), which is the
index the client's speaker palette uses. Segments with no speaker are not turns.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.schemas.speaker_timeline import SpeakerTimeline
from app.schemas.speaker_timeline import SpeakerTimelineEntry
from app.services.speakers.speaker_timeline_queries import MAX_TIMELINE_TURNS
from app.services.speakers.speaker_timeline_queries import TurnRow
from app.services.speakers.speaker_timeline_queries import merged_turns


def build_timeline(rows: list[TurnRow], duration_s: float | None) -> SpeakerTimeline:
    """Assemble the wire shape from merged turns already in start order."""
    ordinals: dict[Any, int] = {}
    first_start: dict[Any, float] = {}
    talk: dict[Any, float] = {}
    turns: list[tuple[float, float, int]] = []
    for row in rows:
        ordinal = ordinals.setdefault(row.speaker_uuid, len(ordinals))
        first_start.setdefault(row.speaker_uuid, row.start_s)
        talk[row.speaker_uuid] = talk.get(row.speaker_uuid, 0.0) + (row.end_s - row.start_s)
        turns.append((row.start_s, row.end_s, ordinal))
    speakers = [
        SpeakerTimelineEntry(
            uuid=uuid,
            ordinal=ordinal,
            first_start_s=first_start[uuid],
            talk_s=round(talk[uuid], 3),
        )
        for uuid, ordinal in ordinals.items()
    ]
    end = max((t[1] for t in turns), default=0.0)
    return SpeakerTimeline(
        duration_s=float(duration_s) if duration_s else end, speakers=speakers, turns=turns
    )


def speaker_timeline(db: Session, media_file: MediaFile) -> SpeakerTimeline:
    """The speaker timeline of one already-authorised file."""
    rows = merged_turns(db, int(media_file.id), limit=MAX_TIMELINE_TURNS)
    return build_timeline(rows, media_file.duration)


def timeline_etag(timeline: SpeakerTimeline) -> str:
    """A strong validator over the answer itself (segments carry no update timestamp)."""
    digest = hashlib.sha256(timeline.model_dump_json().encode()).hexdigest()[:32]
    return f'"{digest}"'
