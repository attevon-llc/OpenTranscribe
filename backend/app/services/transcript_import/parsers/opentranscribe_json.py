"""OpenTranscribe's own JSON export, schema v1 (the current ``format=json`` download).

v1 is ``{"filename", "duration", "segments": [{start_time, end_time, speaker, text}],
"comments"?}`` (the v1 shape of ``services/transcript_export_json.build_json``, which now writes v2: a
superset this parser reads unchanged). Comments are not transcript text and are not imported.
The v2 reader (``schemas/transcript_export_v2.TranscriptExportV2``, plan ``docs/design/v0100_plan.md``
11.2) joins this module with L-IMP2.

Parsed with Pydantic v2 (``model_validate_json``; https://docs.pydantic.dev/latest/concepts/json/):
unknown fields are ignored so a newer export still reads, and every field this importer
uses is bounded.
"""

from __future__ import annotations

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import ValidationError

from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.parsers.base import Utterance
from app.services.transcript_import.parsers.base import Warnings
from app.services.transcript_import.parsers.base import assemble

#: A day of audio; beyond this a "time" is a unit mix-up (milliseconds) not a recording.
MAX_SECONDS = 86_400.0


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


class OpenTranscribeJsonParser:
    """The ``ot_json`` format."""

    format = "ot_json"

    def parse(self, data: bytes, *, hints: ParseHints) -> MeetingDoc:
        """Parse an OpenTranscribe v1 JSON export.

        Raises:
            TranscriptParseError: Not UTF-8 text, not JSON, or not the v1 shape.
        """
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise TranscriptParseError("The file is not valid UTF-8 text.") from exc
        try:
            export = _ExportV1.model_validate_json(text)
        except ValidationError as exc:
            raise TranscriptParseError(
                "The file is not an OpenTranscribe JSON transcript export."
            ) from exc
        return assemble(
            (Utterance(s.start_time, s.end_time, s.speaker or "", s.text) for s in export.segments),
            hints=hints,
            source_format=self.format,
            warnings=Warnings(),
            default_title=export.filename,
        )
