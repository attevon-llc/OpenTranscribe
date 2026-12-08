"""Why an uploaded transcript is refused: a closed set of codes, each with one fixed sentence.

The codes are what the client translates (``importTranscript.reason.<code>``); the English
sentence is the API's own words for a caller that does not. Nothing here is built from
exception text or file content, so a refusal can be shown to the user as it stands.
"""

from __future__ import annotations

from enum import StrEnum

from app.core.exceptions import UnprocessableInputError


class ImportReason(StrEnum):
    """One reason a transcript upload is refused (``detail.reason_code``)."""

    EMPTY_FILE = "empty_file"
    TOO_LARGE = "too_large"
    UNKNOWN_FORMAT = "unknown_format"
    UNSUPPORTED_LANGUAGE = "unsupported_language"
    NOT_UTF8 = "not_utf8"
    BAD_ENCODING = "bad_encoding"
    INVALID_CAPTION_FILE = "invalid_caption_file"
    NOT_AN_EXPORT = "not_an_export"
    NO_TEXT = "no_text"


SENTENCES: dict[ImportReason, str] = {
    ImportReason.EMPTY_FILE: "The file is empty.",
    ImportReason.TOO_LARGE: "The transcript file is larger than the size limit.",
    ImportReason.UNKNOWN_FORMAT: "That transcript format is not supported.",
    ImportReason.UNSUPPORTED_LANGUAGE: "That language is not supported.",
    ImportReason.NOT_UTF8: "The file is not valid UTF-8 text.",
    ImportReason.BAD_ENCODING: "The file is not valid text in the expected encoding.",
    ImportReason.INVALID_CAPTION_FILE: "The file is not a valid caption file of that format.",
    ImportReason.NOT_AN_EXPORT: "The file is not an OpenTranscribe JSON transcript export.",
    ImportReason.NO_TEXT: "The file contains no transcript text.",
}


def refusal(reason: ImportReason) -> UnprocessableInputError:
    """The 422 for ``reason``: ``detail`` is ``{"reason_code", "message"}``, both fixed."""
    return UnprocessableInputError({"reason_code": reason.value, "message": SENTENCES[reason]})
