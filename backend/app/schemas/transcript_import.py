"""Wire models of the transcript import routes (``/api/imports``, #797)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel
from pydantic import Field


class TranscriptFormat(BaseModel):
    """One accepted format; the import dialog is built from these, with no list of its own."""

    token: str = Field(description="The value to send as `format`.")
    label: str = Field(description="The format's name, which is not translated.")
    extensions: list[str] = Field(description="File extensions, lower case, with the dot.")
    speaker_source: Literal["voice_tags", "name_prefix", "speaker_table"] = Field(
        description=(
            "How the format says who is speaking: `voice_tags` (WebVTT voice spans, always "
            "used), `name_prefix` (a 'Name:' at the start of a line, read only when "
            "`speaker_prefix_names` is true) or `speaker_table` (the file lists its speakers)."
        )
    )
    carries_metadata: bool = Field(
        description="The file can carry the recording's date, language, word times and summary."
    )


class TranscriptFormatsResponse(BaseModel):
    """``GET /api/imports/formats``."""

    formats: list[TranscriptFormat]
    max_bytes: int = Field(description="The largest transcript file accepted, in bytes.")


class TranscriptImportAccepted(BaseModel):
    """``POST /api/imports/transcript``: the file parsed, and its import is queued."""

    import_uuid: str = Field(description="Names this import in the worker's log.")
    file_uuid: str = Field(description="The file that appears in the library when it finishes.")
    segment_count: int
    speaker_count: int = Field(
        description="Distinct speakers found. One speaker in a meeting means none were named."
    )
    speakers: list[str] = Field(description="The first speakers by name (at most 50).")
    duration_seconds: float
    word_count: int
    warnings: dict[str, int] = Field(
        default_factory=dict,
        description="Repairs made while reading, by kind (a cue that ended before it began, ...).",
    )
    duplicate_cues: int = Field(
        default=0,
        description="Cues with the same span and text as an earlier one; each is kept, 1 ms apart.",
    )
