"""The round-trippable transcript export, ``opentranscribe.transcript`` schema version 2.

One model for both directions (plan ``docs/design/v0100_plan.md`` section 11.2): the exporter
builds it (``services/transcript_export_json``), the published JSON Schema is generated from it
(``scripts/generate-transcript-schema.py`` writes
``docs-site/static/schemas/opentranscribe-transcript-v2.json``), and the importer reads it back.

It widens the v1 export additively. ``filename``, ``duration``, ``segments[].start_time /
end_time / speaker / text`` and ``comments`` keep their v1 meaning and names, so a v1 reader
keeps working on a v2 file; everything else is new. Unknown fields are ignored on read, so a
later v2.x file still parses.

``schema`` is the one wire name that is a Python-reserved attribute of ``BaseModel``, hence the
single alias in this repo's otherwise alias-free schemas; the field is ``schema_id`` in code.
"""

from __future__ import annotations

from typing import Any
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

SCHEMA_NAME = "opentranscribe.transcript"
SCHEMA_VERSION = 2
SCHEMA_URL = "https://docs.opentranscribe.app/schemas/opentranscribe-transcript-v2.json"


def _is_none(value: object) -> bool:
    """``exclude_if`` predicate: the key is left out of the document, not written as null."""
    return value is None


class _Model(BaseModel):
    """Ignore unknown fields on read; a newer minor version must still parse."""

    model_config = ConfigDict(extra="ignore")


class ExportFile(_Model):
    """The recording the transcript belongs to."""

    uuid: str | None = Field(None, description="The file's public id on the exporting server.")
    title: str
    language: str | None = Field(None, description="BCP-47 / ISO 639 language code.")
    duration: float | None = Field(None, ge=0, description="Seconds.")
    recorded_date: str | None = Field(None, description="Calendar date, YYYY-MM-DD.")
    recorded_date_source: str | None = Field(
        None, description="Where recorded_date came from (for example filename or manual)."
    )


class ExportSpeaker(_Model):
    """One speaker of the recording. ``key`` is stable within this document only."""

    key: str = Field(description="Referenced by segments[].speaker_key; not a database id.")
    label: str = Field(description="The diarization label, for example SPEAKER_00.")
    display_name: str | None = Field(
        None, description="The name shown for this speaker, or null while it is only a label."
    )


class ExportWord(_Model):
    """One timed word."""

    word: str
    start: float = Field(ge=0)
    end: float = Field(ge=0)


class ExportSegment(_Model):
    """One transcript segment."""

    start_time: float = Field(ge=0)
    end_time: float = Field(ge=0)
    speaker: str = Field(description="Display label of the speaker (v1 field, kept).")
    speaker_key: str | None = Field(None, description="Key into speakers[]; null if unassigned.")
    text: str
    words: list[ExportWord] | None = Field(
        None,
        exclude_if=_is_none,
        description=(
            "Word timings, present only when the source had them for every word and none of "
            "the segment's text was masked."
        ),
    )


class ExportSummaryTemplate(_Model):
    """Which note template and which prompt text made the summary."""

    uuid: str | None = None
    name: str | None = None
    content_type: str | None = None
    prompt_text_sha256: str | None = Field(
        None, description="SHA-256 of the prompt text; differs from the live template if edited."
    )


class ExportSummary(_Model):
    """The AI summary as the viewer is allowed to read it (masked like the transcript)."""

    template: ExportSummaryTemplate | None = None
    data: dict[str, Any] = Field(description="The summary's own JSON, without processing metadata.")


class ExportComment(_Model):
    """A comment on the file."""

    timestamp: float | None = Field(None, description="Seconds; null for a general comment.")
    user: str
    text: str


class TranscriptExportV2(_Model):
    """The whole document. Field order here is the order of the written JSON."""

    schema_id: Literal["opentranscribe.transcript"] = Field(alias="schema")
    schema_version: Literal[2]
    filename: str | None = Field(None, description="Original file name (v1 field, kept).")
    duration: float | None = Field(None, ge=0, description="Seconds (v1 field, kept).")
    file: ExportFile
    speakers: list[ExportSpeaker]
    segments: list[ExportSegment]
    summary: ExportSummary | None = Field(None, exclude_if=_is_none)
    comments: list[ExportComment] = Field(default_factory=list)
    redacted: bool = Field(description="True when some enabled category was masked.")

    model_config = ConfigDict(extra="ignore", populate_by_name=True)


def published_json_schema() -> dict[str, Any]:
    """The JSON Schema (draft 2020-12) published for this document, built from the model."""
    schema = TranscriptExportV2.model_json_schema(by_alias=True)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_URL,
        "title": "OpenTranscribe transcript export, version 2",
        **schema,
    }
