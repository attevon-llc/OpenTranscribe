"""Format token -> parser, and what each format is, for the UI. Nothing sniffs content.

The API takes the format token explicitly. ``FORMATS`` is the one description of the accepted
formats: ``GET /api/imports/formats`` serves it, so the import dialog has no second hardcoded
list of formats, extensions or capabilities.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final
from typing import Literal

from app.services.transcript_import.parsers.base import TranscriptParser
from app.services.transcript_import.parsers.captions import CaptionParser
from app.services.transcript_import.parsers.opentranscribe_json import OpenTranscribeJsonParser

#: How a format says who is speaking. ``voice_tags``: WebVTT ``<v Name>`` spans, always used.
#: ``name_prefix``: no speaker field; ``Name:`` at the start of a line is read only when asked.
#: ``speaker_table``: the file lists its speakers (labels and display names).
SpeakerSource = Literal["voice_tags", "name_prefix", "speaker_table"]


@dataclass(frozen=True, slots=True)
class FormatInfo:
    """One accepted transcript format, as the import dialog describes it."""

    token: str
    label: str
    extensions: tuple[str, ...]
    speaker_source: SpeakerSource
    #: Carries the recording's date, language, per-word times and AI summary.
    carries_metadata: bool


PARSERS: dict[str, TranscriptParser] = {
    parser.format: parser
    for parser in (
        CaptionParser("srt"),
        CaptionParser("vtt"),
        CaptionParser("sbv"),
        OpenTranscribeJsonParser(),
    )
}

FORMATS: Final[dict[str, FormatInfo]] = {
    "srt": FormatInfo("srt", "SubRip (SRT)", (".srt",), "name_prefix", False),
    "vtt": FormatInfo("vtt", "WebVTT", (".vtt",), "voice_tags", False),
    "sbv": FormatInfo("sbv", "YouTube captions (SBV)", (".sbv",), "name_prefix", False),
    "ot_json": FormatInfo(
        "ot_json", "OpenTranscribe JSON export", (".json",), "speaker_table", True
    ),
}


def supported_formats() -> list[FormatInfo]:
    """The formats an import may declare, in registration order."""
    return list(FORMATS.values())


def get_parser(format_token: str) -> TranscriptParser:
    """Return the parser for ``format_token``.

    Raises:
        KeyError: The token names no registered format (the caller maps it to a 422).
    """
    return PARSERS[format_token]
