"""Wire schema of ``GET /api/files/{file_uuid}/speaker-timeline``."""

from uuid import UUID

from pydantic import BaseModel
from pydantic import Field


class SpeakerTimelineEntry(BaseModel):
    """One speaker on the timeline; the name is looked up client-side by ``uuid``."""

    uuid: UUID
    ordinal: int = Field(description="Order of first appearance, from 0; the palette index")
    first_start_s: float
    talk_s: float = Field(description="Total speaking time across the returned turns")


class SpeakerTimeline(BaseModel):
    """Who spoke when.

    Attributes:
        duration_s: Media duration, or the last turn's end when the duration is unknown.
        speakers: Speakers with at least one turn, by ordinal.
        turns: ``[start_s, end_s, ordinal]`` per turn: one speaker's segments merged across
            gaps under 0.5 s, in start order, at most 20,000. Unattributed segments are omitted.
    """

    duration_s: float
    speakers: list[SpeakerTimelineEntry]
    turns: list[tuple[float, float, int]]
