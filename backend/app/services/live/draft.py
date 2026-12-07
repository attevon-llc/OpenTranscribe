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


def segment_to_json(seg: DraftSegment) -> dict[str, Any]:
    """A segment as the JSON a checkpoint row stores (words as ``[word, start, end, probability]``)."""
    return {
        "text": seg.text,
        "start": seg.start,
        "end": seg.end,
        "speaker": seg.speaker,
        "words": [[w.word, w.start, w.end, w.probability] for w in seg.words],
    }


def segment_from_json(data: dict[str, Any]) -> DraftSegment:
    """The inverse of :func:`segment_to_json`."""
    return DraftSegment(
        text=data["text"],
        start=float(data["start"]),
        end=float(data["end"]),
        speaker=data.get("speaker"),
        words=tuple(DraftWord(w[0], float(w[1]), float(w[2]), float(w[3])) for w in data["words"]),
    )


def merge_tail(stored: Iterable[DraftSegment], tail: Iterable[DraftSegment]) -> list[DraftSegment]:
    """The session's segments: the stored checkpoints, with the ``SessionEnded`` tail on top.

    The engine checkpoints only finished (end-of-utterance) segments, in time order. When the
    diarizer later relabels a speaker of a segment already checkpointed (or a checkpoint was
    never acknowledged), the engine re-sends at the end every segment from the first affected
    one on (the relabel rule, ``engine/crates/ot-engine-live/src/segments.rs``). So the tail is
    the authority from its first segment's start: stored segments that start there or later
    are replaced, earlier ones are kept. With no relabel the tail starts after every stored
    segment and nothing is replaced.

    Args:
        stored: The checkpoints' segments.
        tail: The segments ``SessionEnded`` carried.

    Returns:
        The kept stored segments followed by the tail.
    """
    tail = list(tail)
    if not tail:
        return list(stored)
    replaced_from = min(seg.start for seg in tail)
    return [*(seg for seg in stored if seg.start < replaced_from), *tail]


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
