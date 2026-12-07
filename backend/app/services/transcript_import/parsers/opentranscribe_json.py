"""OpenTranscribe's own JSON export: schema v1 (the original download) and v2 (round-trippable).

* **v1** is ``{"filename", "duration", "segments": [{start_time, end_time, speaker, text}],
  "comments"?}``. Comments are not transcript text and are not imported.
* **v2** (``"schema": "opentranscribe.transcript"``, ``"schema_version": 2``; plan
  ``docs/design/v0100_plan.md`` 11.2) is read through the SAME Pydantic model the exporter builds
  (``schemas/transcript_export_v2.TranscriptExportV2``), so what ``build_json`` writes and what
  this reads cannot drift apart. It carries the speaker table (label and display name), word
  timings, the language and recorded date, and the summary with the template that made it.

Both are parsed with Pydantic v2 (``model_validate_json``;
https://docs.pydantic.dev/latest/concepts/json/): unknown fields are ignored so a newer export
still reads, and every number this importer uses is bounded. v2 is chosen only by the file's own
``schema_version``; the API still takes the format explicitly (``ot_json``) and nothing sniffs
the file type.
"""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError

from app.schemas.transcript_export_v2 import SCHEMA_VERSION
from app.schemas.transcript_export_v2 import TranscriptExportV2
from app.services.transcript_import.model import DeclaredMetadata
from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.model import Word
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.parsers.base import Utterance
from app.services.transcript_import.parsers.base import Warnings
from app.services.transcript_import.parsers.base import assemble

#: A day of audio; beyond this a "time" is a unit mix-up (milliseconds) not a recording.
MAX_SECONDS = 86_400.0

_NOT_AN_EXPORT = "The file is not an OpenTranscribe JSON transcript export."


class _SegmentV1(BaseModel):
    model_config = ConfigDict(extra="ignore")

    start_time: float = Field(ge=0, le=MAX_SECONDS, allow_inf_nan=False)
    end_time: float = Field(ge=0, le=MAX_SECONDS, allow_inf_nan=False)
    speaker: str | None = None
    text: str


class _ExportV1(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filename: str | None = None
    segments: list[_SegmentV1]


class _Version(BaseModel):
    """Just the version, so a v2 file is validated as v2 and its errors are v2's."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int | None = None


class OpenTranscribeJsonParser:
    """The ``ot_json`` format."""

    format = "ot_json"

    def parse(self, data: bytes, *, hints: ParseHints) -> MeetingDoc:
        """Parse an OpenTranscribe JSON export, v1 or v2.

        Raises:
            TranscriptParseError: Not UTF-8 text, not JSON, or not either shape.
        """
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise TranscriptParseError("The file is not valid UTF-8 text.") from exc
        try:
            version = _Version.model_validate_json(text).schema_version
            if version == SCHEMA_VERSION:
                return self._parse_v2(TranscriptExportV2.model_validate_json(text), hints)
            return self._parse_v1(_ExportV1.model_validate_json(text), hints)
        except ValidationError as exc:
            raise TranscriptParseError(_NOT_AN_EXPORT) from exc

    def _parse_v1(self, export: _ExportV1, hints: ParseHints) -> MeetingDoc:
        return assemble(
            (Utterance(s.start_time, s.end_time, s.speaker or "", s.text) for s in export.segments),
            hints=hints,
            source_format=self.format,
            warnings=Warnings(),
            default_title=export.filename,
        )

    def _parse_v2(self, export: TranscriptExportV2, hints: ParseHints) -> MeetingDoc:
        """A v2 export: speakers by label with their display names, words, date and summary."""
        labels = {s.key: s.label for s in export.speakers}
        utterances = []
        for segment in export.segments:
            if max(segment.start_time, segment.end_time) > MAX_SECONDS:
                raise TranscriptParseError(_NOT_AN_EXPORT)
            label = labels.get(segment.speaker_key or "", segment.speaker)
            words = [Word(w.word, w.start, w.end) for w in segment.words] if segment.words else None
            utterances.append(
                Utterance(segment.start_time, segment.end_time, label, segment.text, words)
            )
        summary, template = _summary_of(export)
        declared = DeclaredMetadata(
            language=export.file.language or None,
            recorded_date=_calendar_date(export.file.recorded_date),
            recorded_date_source=export.file.recorded_date_source,
            duration=export.file.duration if export.file.duration else export.duration,
            speaker_display_names={
                s.label: s.display_name for s in export.speakers if s.display_name
            },
            summary=summary,
            summary_template=template,
        )
        return assemble(
            utterances,
            hints=hints,
            source_format=self.format,
            warnings=Warnings(),
            default_title=export.file.title or export.filename,
            declared=declared,
        )


def _calendar_date(value: str | None) -> str | None:
    """``YYYY-MM-DD`` when ``value`` is one, else ``None`` (a bad date is dropped, not guessed)."""
    try:
        return date.fromisoformat(value[:10]).isoformat() if value else None
    except ValueError:
        return None


def _summary_of(export: TranscriptExportV2) -> tuple[dict | None, dict | None]:
    if export.summary is None or not export.summary.data:
        return None, None
    template = export.summary.template.model_dump() if export.summary.template else None
    return dict(export.summary.data), template
