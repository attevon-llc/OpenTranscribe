"""The parser contract and the one place a parsed cue list becomes a ``MeetingDoc``.

A parser is a pure function of bytes: no database, no clock, no network. It returns the
shared ``MeetingDoc`` so the same timings, row construction and writer serve every format.
Malformed input raises :class:`TranscriptParseError` with a fixed, user-safe sentence; the
library's own message (which can quote file content) is never forwarded.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from typing import Protocol

from app.services.transcript_import.model import TIMING_REAL
from app.services.transcript_import.model import DeclaredMetadata
from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.model import TimingInfo
from app.services.transcript_import.model import Turn
from app.services.transcript_import.model import Word
from app.services.transcript_import.reasons import SENTENCES
from app.services.transcript_import.reasons import ImportReason

#: ``MeetingDoc.corpus`` for anything a user imported (the eval adapters name their corpus).
IMPORT_CORPUS = "import"

DEFAULT_SPEAKER = "Speaker"
DEFAULT_TITLE = "Imported transcript"

#: Upper bound on one speaker label; longer text is not a name.
MAX_SPEAKER_LABEL_CHARS = 80


class TranscriptParseError(ValueError):
    """The bytes are not a valid transcript of the declared format.

    The message is a fixed sentence safe to show a user; it never echoes file content.
    ``reason`` is the closed code the client translates.
    """

    def __init__(self, reason: ImportReason) -> None:
        """Carry ``reason``; the message is its fixed sentence."""
        super().__init__(SENTENCES[reason])
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ParseHints:
    """What the caller knows that the file itself does not say.

    Attributes:
        meeting_id: Stable id for the import (the service passes the file uuid). Feeds the
            deterministic segment/speaker ids, so it must be unique per imported file.
        title: Display title the user chose; wins over everything the file says.
        fallback_title: Used when neither ``title`` nor the file names one (the caller passes
            the uploaded file's name without its extension); then :data:`DEFAULT_TITLE`.
        language: ISO language code the user declared.
        encoding: Text encoding of a caption file WITHOUT a byte-order mark (UTF-8 by
            default); a BOM always wins.
        speaker_prefix_names: Read ``Name:`` at the start of a caption line as the speaker
            (a heuristic, applied only when the user asks for it).
        default_speaker: Label for text with no speaker information.
    """

    meeting_id: str = ""
    title: str | None = None
    fallback_title: str | None = None
    language: str = "en"
    encoding: str | None = None
    speaker_prefix_names: bool = False
    default_speaker: str = DEFAULT_SPEAKER


class TranscriptParser(Protocol):
    """One input format."""

    #: Token the API/registry knows the format by (``srt``, ``vtt``, ``sbv``, ``ot_json``).
    format: str

    def parse(self, data: bytes, *, hints: ParseHints) -> MeetingDoc:
        """Parse ``data`` into a meeting with real (source-supplied) timings.

        Raises:
            TranscriptParseError: The bytes are not valid for this format.
        """
        ...


@dataclass(slots=True)
class Utterance:
    """One timed, attributed piece of text as a source recorded it."""

    start: float
    end: float
    speaker: str
    text: str
    words: list[Word] | None = None


@dataclass(slots=True)
class Warnings:
    """Counts of repairs a parser made, surfaced to the user instead of hidden."""

    counts: dict[str, int] = field(default_factory=dict)

    def add(self, key: str, n: int = 1) -> None:
        """Record ``n`` occurrences of the repair ``key``."""
        if n:
            self.counts[key] = self.counts.get(key, 0) + n


def clean_text(text: str) -> str:
    """Collapse all whitespace (including line breaks within a cue) to single spaces."""
    return " ".join(text.split())


def assemble(
    utterances: Iterable[Utterance],
    *,
    hints: ParseHints,
    source_format: str,
    warnings: Warnings,
    default_title: str | None = None,
    declared: DeclaredMetadata | None = None,
) -> MeetingDoc:
    """Build the ``MeetingDoc``: repair bad spans, drop empty text, number the turns.

    * ``end < start`` is repaired to a zero-width span at ``start`` (``end_before_start``):
      the onset, which is what a citation points at, is kept and the text is not lost.
    * A negative start is clamped to 0 (``negative_start``).
    * Empty text (a bare ``♪`` cue, a blank block) is dropped (``empty_text``).
    * Overlapping spans are kept as they are: overlap is real in a meeting, and
      ``rows.build_segment_rows`` orders by time.

    The timing is declared ``real`` because the times are the source's own; nothing here
    generates one.

    Raises:
        TranscriptParseError: No utterance with text remains.
    """
    turns: list[Turn] = []
    for u in utterances:
        text = clean_text(u.text)
        if not text:
            warnings.add("empty_text")
            continue
        start, end = u.start, u.end
        if start < 0:
            start = 0.0
            warnings.add("negative_start")
        if end < start:
            end = start
            warnings.add("end_before_start")
        speaker = clean_text(u.speaker)[:MAX_SPEAKER_LABEL_CHARS] or hints.default_speaker
        turns.append(
            Turn(
                turn_index=len(turns),
                speaker=speaker,
                text=text,
                start=start,
                end=end,
                words=u.words,
            )
        )
    if not turns:
        raise TranscriptParseError(ImportReason.NO_TEXT)
    return MeetingDoc(
        corpus=IMPORT_CORPUS,
        meeting_id=hints.meeting_id,
        title=(hints.title or default_title or hints.fallback_title or DEFAULT_TITLE).strip()
        or DEFAULT_TITLE,
        turns=turns,
        language=hints.language,
        timing=TimingInfo(source=TIMING_REAL, reference=f"import:{source_format}"),
        extra={"source_format": source_format, "parse_warnings": dict(warnings.counts)},
        declared=declared or DeclaredMetadata(),
    )
