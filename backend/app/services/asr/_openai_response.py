"""One parser for OpenAI-shaped transcription responses.

Shared by ``OpenAIASRProvider`` (api.openai.com) and ``OpenAICompatibleProvider`` (any server
that speaks ``POST /audio/transcriptions``) so the segment / word / speaker mapping cannot drift
between them. Works on the SDK's response models (``TranscriptionVerbose``,
``TranscriptionDiarized``, ``Transcription``) via ``getattr``: each field is optional because
``json`` responses carry only ``text`` and servers differ on the rest.

``avg_logprob`` (a log-probability averaged over a segment's tokens) becomes a 0-1 confidence
via ``exp`` clamped to [0, 1]. ``verbose_json`` returns ``words`` as one flat list beside
``segments``; each word is attached to the segment that contains its midpoint (nearest segment
when none does).
"""

from __future__ import annotations

import math
from typing import Any

from .base import normalize_speaker_label
from .types import ASRSegment
from .types import ASRWord


def _confidence(segment: Any) -> float | None:
    avg_logprob = getattr(segment, "avg_logprob", None)
    if avg_logprob is None:
        return None
    return max(0.0, min(1.0, math.exp(avg_logprob)))


def _words_of(resp: Any) -> list[ASRWord]:
    return [
        ASRWord(
            word=str(getattr(w, "word", "")),
            start=float(getattr(w, "start", 0.0) or 0.0),
            end=float(getattr(w, "end", 0.0) or 0.0),
            confidence=None,
        )
        for w in (getattr(resp, "words", None) or [])
    ]


def _attach_words(segments: list[ASRSegment], words: list[ASRWord]) -> None:
    for word in words:
        mid = (word.start + word.end) / 2
        target = next((s for s in segments if s.start <= mid <= s.end), None)
        if target is None:
            target = min(segments, key=lambda s: min(abs(mid - s.start), abs(mid - s.end)))
        target.words.append(word)


def parse_openai_segments(resp: Any) -> list[ASRSegment]:
    """Map an OpenAI-shaped transcription response onto ``ASRSegment`` objects.

    Args:
        resp: An SDK transcription response (any ``response_format``).

    Returns:
        The segments (with words attached when the response has them). A response with no
        segments yields one segment carrying the text, spanning the words when present and
        ``0.0``/``0.0`` otherwise.
    """
    words = _words_of(resp)
    raw_segments = getattr(resp, "segments", None)
    if not raw_segments:
        text = getattr(resp, "text", "") or ""
        if words:
            return [ASRSegment(text=text, start=words[0].start, end=words[-1].end, words=words)]
        return [ASRSegment(text=text, start=0.0, end=0.0)]

    segments: list[ASRSegment] = []
    for sd in raw_segments:
        # Only diarized_json segments carry ``speaker`` ("Speaker 1", ...).
        raw_speaker = getattr(sd, "speaker", None)
        segments.append(
            ASRSegment(
                text=getattr(sd, "text", str(sd)),
                start=getattr(sd, "start", 0.0),
                end=getattr(sd, "end", 0.0),
                speaker=normalize_speaker_label(raw_speaker) if raw_speaker else None,
                confidence=_confidence(sd),
            )
        )
    if words:
        _attach_words(segments, words)
    return segments
