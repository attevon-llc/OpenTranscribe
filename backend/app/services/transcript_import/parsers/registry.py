"""Format token -> parser. The API takes the token explicitly; nothing sniffs content."""

from __future__ import annotations

from app.services.transcript_import.parsers.base import TranscriptParser
from app.services.transcript_import.parsers.captions import CaptionParser
from app.services.transcript_import.parsers.opentranscribe_json import OpenTranscribeJsonParser

PARSERS: dict[str, TranscriptParser] = {
    parser.format: parser
    for parser in (
        CaptionParser("srt"),
        CaptionParser("vtt"),
        CaptionParser("sbv"),
        OpenTranscribeJsonParser(),
    )
}


def supported_formats() -> list[str]:
    """The format tokens an import may declare, in registration order."""
    return list(PARSERS)


def get_parser(format_token: str) -> TranscriptParser:
    """Return the parser for ``format_token``.

    Raises:
        KeyError: The token names no registered format (the caller maps it to a 422).
    """
    return PARSERS[format_token]
