"""The live draft: the segments of a finished session as a transcript result (issue #69).

The engine's final segments carry generic speaker numbers, which are stable within one session
and mean nothing outside it. The draft names them ``SPEAKER_XX`` in number order and sets no
profile: whatever the engine suggested about who a speaker is stays a suggestion, and the batch
pass that replaces the draft decides the record (plan ``v080_opt_wave4_plan.md`` section 13.3).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from dataclasses import field
from typing import Any


@dataclass(frozen=True)
class DraftWord:
    """One recognised word, in session seconds."""

    word: str
    start: float
    end: float
    probability: float


@dataclass(frozen=True)
class DraftSegment:
    """A final segment of the session and the generic speaker number the engine gave it."""

    text: str
    start: float
    end: float
    speaker: int | None = None
    words: tuple[DraftWord, ...] = field(default_factory=tuple)


def speaker_label(number: int) -> str:
    """The batch pipeline's label for a generic speaker number (``SPEAKER_00``, ``SPEAKER_01``)."""
    return f"SPEAKER_{number:02d}"


def build_draft(tail: Iterable[DraftSegment], *, language: str | None) -> dict[str, Any]:
    """The draft of a session as a ``segments`` result, in time order.

    A segment with no speaker number carries no ``speaker`` key, so the save path's own rule
    (the canonical ``SPEAKER_00`` fallback) applies to it.

    Args:
        tail: The session's final segments, in any order.
        language: The session's language, or ``None`` when it was ``auto``.

    Returns:
        ``{"segments": [...], "language": ...}`` in the shape the speaker and save functions read.
    """
    segments: list[dict[str, Any]] = []
    for seg in sorted(tail, key=lambda s: (s.start, s.end)):
        row: dict[str, Any] = {
            "text": seg.text,
            "start": seg.start,
            "end": seg.end,
            "words": [
                {"word": w.word, "start": w.start, "end": w.end, "probability": w.probability}
                for w in seg.words
            ],
        }
        if seg.speaker is not None:
            row["speaker"] = speaker_label(seg.speaker)
        segments.append(row)
    return {"segments": segments, "language": language}
