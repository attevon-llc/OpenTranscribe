"""Which stretches of a recording a reader must not hear (#1196 phase 2).

Pure: no I/O. The engine's ``MediaService.Redact`` silences (or tones over) the intervals this
returns; this module only decides them, from the same cached spans and the same policy rule the text
maskers use (``spans.active_spans``: categories the reader masks, minus the ones they revealed).

Every choice here errs toward a WIDER interval, because the failure that matters is a word left
audible:

* each span's words are padded by :data:`~app.core.redaction_defaults.AUDIO_MASK_PAD_S` on both
  sides (word timings are estimates), and intervals closer than
  :data:`~app.core.redaction_defaults.AUDIO_MASK_MERGE_GAP_S` after padding become one;
* a toxicity span silences its whole segment (toxicity is scored per segment, so there is no
  word range to narrow to);
* a segment whose word timings no longer describe its text (an edit clears them, see
  ``strict_word_offsets``), that has none, or whose masked word has no usable time is silenced
  whole instead of guessed at;
* a span that cannot be read raises :class:`AudioMaskError`, so the caller renders nothing
  rather than a copy with the word still in it.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable
from typing import Any
from typing import NamedTuple
from typing import Protocol

from app.core import redaction_defaults
from app.core.redaction_config import EffectiveRedactionConfig
from app.services.redaction.spans import MalformedSpanError
from app.services.redaction.spans import RedactionSpan
from app.services.redaction.spans import StaleWordTimingsError
from app.services.redaction.spans import active_spans
from app.services.redaction.spans import map_char_span_to_words
from app.services.redaction.spans import strict_word_offsets

Interval = tuple[float, float]


class AudioMaskError(ValueError):
    """A span of this file cannot be read, so no interval set can be trusted to cover it."""


class SegmentLike(Protocol):
    """The columns of ``TranscriptSegment`` the intervals are computed from."""

    @property
    def start_time(self) -> float:
        """Segment start, seconds."""
        ...

    @property
    def end_time(self) -> float:
        """Segment end, seconds."""
        ...

    @property
    def text(self) -> str:
        """The segment's original text."""
        ...

    @property
    def words(self) -> list[dict[str, Any]] | None:
        """Word timings, or ``None``."""
        ...

    @property
    def redactions(self) -> list[dict[str, Any]] | None:
        """Cached detection spans, or ``None``."""
        ...


class SpanSegment(NamedTuple):
    """One loaded row of a segment that carries spans; the column order of its query."""

    start_time: float
    end_time: float
    text: str
    words: list[dict[str, Any]] | None
    redactions: list[dict[str, Any]] | None


def _timed(word: dict[str, Any], key: str) -> float | None:
    """A word's start or end in seconds, or ``None`` when it has no usable time."""
    value = word.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def _word_range(segment: SegmentLike, spans: list[RedactionSpan]) -> list[Interval] | None:
    """The time of each span's words, or ``None`` when any of them cannot be trusted."""
    try:
        offsets = strict_word_offsets(segment.text, segment.words)
    except StaleWordTimingsError:
        return None
    words = segment.words or []
    ranges: list[Interval] = []
    for span in spans:
        first, last = map_char_span_to_words(offsets, span.char_start, span.char_end)
        if first is None or last is None:
            return None
        start, end = _timed(words[first], "start"), _timed(words[last], "end")
        if start is None or end is None or end <= start:
            return None
        ranges.append((start, end))
    return ranges


def _segment_intervals(segment: SegmentLike, spans: list[RedactionSpan]) -> list[Interval]:
    whole = [(float(segment.start_time), float(segment.end_time))]
    if any(span.category == "toxicity" for span in spans):
        return whole
    return _word_range(segment, spans) or whole


def _pad_and_merge(raw: list[Interval]) -> list[Interval]:
    pad = redaction_defaults.AUDIO_MASK_PAD_S
    gap = redaction_defaults.AUDIO_MASK_MERGE_GAP_S
    merged: list[Interval] = []
    for start, end in sorted((max(0.0, s - pad), e + pad) for s, e in raw):
        if merged and start - merged[-1][1] < gap:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def intervals_for(
    segments: Iterable[SegmentLike],
    cfg: EffectiveRedactionConfig,
    *,
    revealed: set[str],
) -> list[Interval]:
    """The padded, merged ``(start_s, end_s)`` intervals to silence for this reader.

    Args:
        segments: The file's segments (only those with cached spans matter).
        cfg: The reader's effective policy, admin floor folded in.
        revealed: Categories the owner chose to reveal. Locked categories are removed from it:
            an admin-forced category is never audible, whatever was asked.

    Returns:
        Sorted, non-overlapping intervals; empty when the policy masks nothing here.

    Raises:
        AudioMaskError: A cached span has a character range but cannot be read.
    """
    if not cfg.masks_anything:
        return []
    reveal = set(revealed) - set(cfg.locked_categories)
    raw: list[Interval] = []
    for segment in segments:
        if not segment.redactions:
            continue
        try:
            spans = active_spans(segment.redactions, cfg.enabled_categories, reveal)
        except MalformedSpanError as exc:
            raise AudioMaskError(str(exc)) from exc
        if spans:
            raw.extend(_segment_intervals(segment, spans))
    return _pad_and_merge(raw)


def audio_mask_fingerprint(intervals: list[Interval], style: str) -> str:
    """Short stable digest naming one rendered masked copy.

    It is computed from the intervals themselves rather than from the policy and the span set:
    the intervals are everything about the policy, the spans, the words' timings and the
    revealed set that reaches the audio, so two readers who would hear the same thing share one
    object, and an edit, a re-detect or a changed policy that moves any interval changes the
    key. Milliseconds are the resolution; the render version and detection model version are
    part of it so a change of either re-renders.
    """
    material = json.dumps(
        {
            "render": redaction_defaults.AUDIO_MASK_RENDER_VERSION,
            "model": redaction_defaults.REDACTION_MODEL_VERSION,
            "style": style,
            "ms": [[round(s * 1000), round(e * 1000)] for s, e in intervals],
        },
        sort_keys=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:12]
