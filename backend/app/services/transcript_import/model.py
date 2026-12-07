"""Source-agnostic data model for a transcript that did not come from our ASR.

Two producers fill these structures: the eval-corpus adapters
(``app.scripts.corpus_injection``, issue #403) and the transcript-import parsers
(``parsers/``, issue #797). A writer then turns them into ``MediaFile`` /
``Speaker`` / ``TranscriptSegment`` rows and hands off to the production
search-indexing task.

Nothing here knows about SQLAlchemy or OpenSearch on purpose: an adapter can be
unit-tested against files on disk with no stack running.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from typing import Any

# Timing provenance values. Recorded on the MediaFile row, in the manifest, and
# checked by ``timings.assert_real_timings`` before any latency/timing metric is
# allowed to read a file's segment times.
TIMING_REAL = "real"
TIMING_SYNTHETIC = "synthetic"


@dataclass(slots=True)
class Word:
    """One timed word. Only ever populated from a real timed source."""

    word: str
    start: float
    end: float

    def as_dict(self) -> dict[str, Any]:
        """The ``TranscriptSegment.words`` JSON shape, times rounded to milliseconds."""
        return {"word": self.word, "start": round(self.start, 3), "end": round(self.end, 3)}


@dataclass(slots=True)
class Turn:
    """One speaker turn as the source corpus records it.

    ``start``/``end`` are ``None`` until timings are resolved — either aligned
    against a timed reference corpus or generated synthetically. ``turn_index``
    is the index into the *source* corpus's turn list and is what gold
    relevance spans (e.g. QMSum ``relevant_text_span``) address, so it is
    preserved verbatim into the manifest even when segments end up reordered by
    time.
    """

    turn_index: int
    speaker: str
    text: str
    start: float | None = None
    end: float | None = None
    words: list[Word] | None = None


@dataclass(slots=True)
class TimingInfo:
    """Where a meeting's segment times came from.

    ``source`` is ``TIMING_REAL`` only when every reported time was aligned to a
    timed reference recording. Anything else is ``TIMING_SYNTHETIC`` and must
    never feed a duration, latency, WER-by-time or diarization metric.
    """

    source: str = TIMING_SYNTHETIC
    reference: str | None = None  # e.g. "icsi:Bdb001" / "ami:ES2004a"
    aligned_turns: int = 0
    total_turns: int = 0
    params: dict[str, Any] | None = None  # synthetic generator parameters

    @property
    def alignment_rate(self) -> float:
        """Share of turns whose time came from the reference (0.0 when there are none)."""
        return (self.aligned_turns / self.total_turns) if self.total_turns else 0.0

    @property
    def is_real(self) -> bool:
        """Whether the times are the source's own, not generated."""
        return self.source == TIMING_REAL


@dataclass(slots=True)
class DeclaredMetadata:
    """What the source file itself says about the recording (an OpenTranscribe export does).

    Caption formats say nothing of this kind, so every field is optional. None of it is
    inferred: a value is here only because the file stated it.

    Attributes:
        language: The language code the file states (the importer's own choice outranks it).
        recorded_date: ``YYYY-MM-DD`` the exporting server held for the recording.
        recorded_date_source: Where that server got the date (``filename``, ``manual``, ...).
        duration: The recording's length in seconds, which can exceed the last segment's end.
        speaker_display_names: Speaker label -> the name shown for it, when a name was set.
        summary: The exported summary's own JSON, ``None`` when the file carries none.
        summary_template: The note-template stamp the summary was made with.
    """

    language: str | None = None
    recorded_date: str | None = None
    recorded_date_source: str | None = None
    duration: float | None = None
    speaker_display_names: dict[str, str] = field(default_factory=dict)
    summary: dict[str, Any] | None = None
    summary_template: dict[str, Any] | None = None


@dataclass(slots=True)
class MeetingDoc:
    """A single meeting or recording, parsed and ready to write."""

    corpus: str
    meeting_id: str
    title: str
    turns: list[Turn]
    language: str = "en"
    timing: TimingInfo = field(default_factory=TimingInfo)
    extra: dict[str, Any] = field(default_factory=dict)
    declared: DeclaredMetadata = field(default_factory=DeclaredMetadata)

    @property
    def word_count(self) -> int:
        """Whitespace-separated words across every turn."""
        return sum(len(t.text.split()) for t in self.turns)

    @property
    def speakers(self) -> list[str]:
        """Distinct speaker labels in order of first appearance."""
        seen: dict[str, None] = {}
        for t in self.turns:
            seen.setdefault(t.speaker, None)
        return list(seen)

    @property
    def duration(self) -> float:
        """The latest turn end, or 0.0 when no turn is timed."""
        ends = [t.end for t in self.turns if t.end is not None]
        return max(ends) if ends else 0.0
