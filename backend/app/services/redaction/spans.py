"""Redaction span model + the read-time masking function.

This module is PURE (no I/O, no heavy deps) so it is trivially unit-testable and
safe to import in the API process. ``apply_redactions`` is the single function
every read surface (API, subtitle/export, search snippet, LLM builder) calls.
"""

from __future__ import annotations

import html
import logging
from typing import Any

from pydantic import BaseModel
from pydantic import Field
from pydantic import ValidationError

logger = logging.getLogger(__name__)

# Category priority — when two spans overlap, the higher-priority label survives.
_CATEGORY_PRIORITY: dict[str, int] = {
    "pii": 3,
    "toxicity": 2,
    "profanity": 1,
    "custom": 0,
}

VALID_STYLES = ("label", "asterisks", "first_letter", "blur")


class RedactionSpan(BaseModel):
    """A single detected region to redact within a segment's text."""

    char_start: int
    char_end: int  # exclusive
    word_start: int | None = None  # index into segment.words (for blur/seek)
    word_end: int | None = None  # inclusive
    category: str  # "pii" | "toxicity" | "profanity" | "custom"
    entity_type: str  # "NAME" | "EMAIL" | "PHONE" | "PROFANITY" | "CUSTOM" | ...
    detector: str = "wordlist"  # "presidio" | "gliner" | "toxicity" | "wordlist" | "llm"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    # What found it, when a versioned analyzer did: the engine's ``pii_revision`` on PII spans
    # (``ot_pii::PII_REVISION``). Left out of the dump when unset (pydantic's ``exclude_if``),
    # so every other span caches exactly as it always has.
    revision: str | None = Field(default=None, exclude_if=lambda v: v is None)


class MalformedSpanError(ValueError):
    """A cached span claims a character range but cannot be read.

    Dropping it would send the text it covered out unmasked, so masking fails closed
    instead: the caller withholds or rejects the text.
    """


def _coerce(span: Any) -> RedactionSpan | None:
    """Coerce a dict or RedactionSpan into a RedactionSpan.

    Returns None for an entry that is not a span at all (no character range: a score
    blob or foreign data).

    Raises:
        MalformedSpanError: the entry has a character range but fails validation.
    """
    if isinstance(span, RedactionSpan):
        return span
    if isinstance(span, dict):
        if "char_start" not in span and "char_end" not in span:
            return None
        try:
            return RedactionSpan(**span)
        except (ValidationError, TypeError) as exc:
            logger.exception("Unreadable cached redaction span; failing closed")
            raise MalformedSpanError("unreadable cached redaction span") from exc
    return None


def placeholder(text: str, span: RedactionSpan, style: str) -> str:
    """Render the replacement string for one span according to the mask style."""
    original = text[span.char_start : span.char_end]
    if style == "asterisks":
        return "*" * max(1, len(original))
    if style == "first_letter":
        if not original:
            return "*"
        return original[0] + "*" * (len(original) - 1)
    if style == "blur":
        # Sanitizer-safe: escape the original so it can't inject markup. The UI
        # blurs via CSS and reveals (when authorized) on hover/click.
        return f'<span class="redacted" data-cat="{html.escape(span.category)}">{html.escape(original)}</span>'
    # default "label"
    return f"[{span.entity_type}]"


def _merge_spans(spans: list[RedactionSpan]) -> list[RedactionSpan]:
    """Sort, clamp-free de-overlap. Overlapping spans merge; higher priority wins the label."""
    if not spans:
        return []
    # Sort by start, then by descending priority so the higher-priority span leads at a tie.
    ordered = sorted(
        spans,
        key=lambda s: (s.char_start, -_CATEGORY_PRIORITY.get(s.category, 0)),
    )
    merged: list[RedactionSpan] = [ordered[0]]
    for span in ordered[1:]:
        last = merged[-1]
        if span.char_start < last.char_end:  # true overlap
            # Extend range; keep the higher-priority label.
            new_end = max(last.char_end, span.char_end)
            if _CATEGORY_PRIORITY.get(span.category, 0) > _CATEGORY_PRIORITY.get(last.category, 0):
                winner = span
            else:
                winner = last
            merged[-1] = RedactionSpan(
                char_start=last.char_start,
                char_end=new_end,
                word_start=last.word_start,
                word_end=span.word_end if span.word_end is not None else last.word_end,
                category=winner.category,
                entity_type=winner.entity_type,
                detector=winner.detector,
                confidence=max(last.confidence, span.confidence),
            )
        else:
            merged.append(span)
    return merged


def active_spans(
    spans: list[Any], enabled_categories: set[str], reveal_categories: set[str]
) -> list[RedactionSpan]:
    """The cached spans a reader's policy masks: enabled categories minus the revealed ones.

    The ONE selection rule. :func:`apply_redactions` masks text with it and the audio mask
    (``audio_mask.intervals_for``) silences the same words with it, so the two cannot drift.
    Entries that are not spans (toxicity score blobs) are skipped.

    Raises:
        MalformedSpanError: An entry has a character range but cannot be read.
    """
    selected: list[RedactionSpan] = []
    for raw in spans:
        span = _coerce(raw)
        if span is None:
            continue
        if span.category in enabled_categories and span.category not in reveal_categories:
            selected.append(span)
    return selected


def apply_redactions(
    text: str,
    spans: list[Any],
    *,
    style: str = "label",
    enabled_categories: set[str] | None = None,
    reveal_categories: set[str] | None = None,
) -> tuple[str, list[RedactionSpan]]:
    """Mask ``text`` using ``spans``.

    Pure, microsecond-scale. Returns ``(masked_text, applied_spans)``.

    Args:
        text: The original (unmasked) segment text.
        spans: Cached spans (dicts or ``RedactionSpan``); toxicity score blobs are
            ignored here (they carry no char range).
        style: One of ``label`` | ``asterisks`` | ``first_letter`` | ``blur``.
        enabled_categories: Categories to actually mask. ``None`` → mask all.
        reveal_categories: Categories the (authorized) viewer chose to reveal; these
            are NOT masked even if enabled. Admin-forced categories must be excluded
            from this set by the caller.
    """
    if not text or not spans:
        return text, []
    if style not in VALID_STYLES:
        style = "label"
    enabled = enabled_categories if enabled_categories is not None else set(_CATEGORY_PRIORITY)
    reveal = reveal_categories or set()

    n = len(text)
    candidates: list[RedactionSpan] = []
    for span in active_spans(spans, enabled, reveal):
        # Clamp to text bounds (defensive — text may have changed after an edit).
        start = max(0, min(span.char_start, n))
        end = max(0, min(span.char_end, n))
        if end <= start:
            continue
        candidates.append(span.model_copy(update={"char_start": start, "char_end": end}))

    applied = _merge_spans(candidates)
    if not applied:
        return text, []

    out: list[str] = []
    cursor = 0
    for span in applied:
        if span.char_start > cursor:
            out.append(text[cursor : span.char_start])
        out.append(placeholder(text, span, style))
        cursor = span.char_end
    if cursor < n:
        out.append(text[cursor:])
    return "".join(out), applied


def build_word_offsets(text: str, words: list[dict] | None) -> list[tuple[int, int]]:
    """Locate each word token's [start, end) char offset within ``text``.

    Uses a moving cursor + ``str.find`` so attached punctuation / extra spaces don't
    break alignment. Returns ``[]`` if ``words`` is missing or can't be aligned.
    """
    if not words:
        return []
    offsets: list[tuple[int, int]] = []
    cursor = 0
    for w in words:
        token = str(w.get("word", "")).strip()
        if not token:
            offsets.append((cursor, cursor))
            continue
        idx = text.find(token, cursor)
        if idx < 0:
            # Fall back: search from the very start once (handles minor reordering).
            idx = text.find(token)
        if idx < 0:
            offsets.append((cursor, cursor))
            continue
        offsets.append((idx, idx + len(token)))
        cursor = idx + len(token)
    return offsets


class StaleWordTimingsError(ValueError):
    """A segment's word timings do not describe its text.

    Raised by :func:`strict_word_offsets`. Media redaction mutes audio over the words a span
    maps to, so it must refuse (or widen to the whole segment) rather than mute an interval
    taken from words the text has moved away from.
    """


def strict_word_offsets(text: str, words: list[dict] | None) -> list[tuple[int, int]]:
    """Locate each word in ``text`` in order, or raise when the words are not the text's own.

    Unlike :func:`build_word_offsets` (read-time masking, where a wrong guess only blurs the
    wrong word) this never re-searches from the start and never tolerates leftovers: every
    token must be found after the previous one, and no word may sit unmatched in the text
    between or after them. Text with no timings at all is stale too, since an edit clears
    them (``update_single_transcript_segment``); only empty text needs none.

    Raises:
        StaleWordTimingsError: ``words`` is missing, a token is not found in order, or the
            text holds words that no timing covers.
    """
    if not text.strip():
        return []
    if not words:
        raise StaleWordTimingsError("the segment has no word timings")
    offsets: list[tuple[int, int]] = []
    cursor = 0
    for w in words:
        token = str(w.get("word", "")).strip()
        if not token:
            offsets.append((cursor, cursor))
            continue
        idx = text.find(token, cursor)
        if idx < 0:
            raise StaleWordTimingsError(f"word {token!r} is not in the text after offset {cursor}")
        if any(ch.isalnum() for ch in text[cursor:idx]):
            raise StaleWordTimingsError(f"text before {token!r} has words no timing covers")
        offsets.append((idx, idx + len(token)))
        cursor = idx + len(token)
    if any(ch.isalnum() for ch in text[cursor:]):
        raise StaleWordTimingsError("text after the last timed word has words no timing covers")
    return offsets


def map_char_span_to_words(
    word_offsets: list[tuple[int, int]], char_start: int, char_end: int
) -> tuple[int | None, int | None]:
    """Return (word_start, word_end inclusive) for the words intersecting a char span."""
    if not word_offsets:
        return None, None
    first = last = None
    for i, (ws, we) in enumerate(word_offsets):
        if we > char_start and ws < char_end:  # intersects
            if first is None:
                first = i
            last = i
    return first, last


def shift_offsets_through_masks(
    text: str,
    applied: list[Any],
    style: str,
    offsets: list[tuple[int, int]],
) -> list[tuple[int, int] | None]:
    """Move ``[start, end)`` offsets in the original ``text`` to the masked text.

    ``applied`` is what :func:`apply_redactions` returned (spans or dicts) for the same
    ``text`` and ``style``. An offset that touches a masked span has no place in the masked
    text and maps to ``None``; every other offset is shifted by the length change of the spans
    before it.
    """
    if style not in VALID_STYLES:
        style = "label"
    spans = sorted(
        (s for s in (_coerce(raw) for raw in applied) if s is not None),
        key=lambda s: s.char_start,
    )
    deltas = [len(placeholder(text, s, style)) - (s.char_end - s.char_start) for s in spans]
    out: list[tuple[int, int] | None] = []
    for start, end in offsets:
        shift = 0
        hit = False
        for span, delta in zip(spans, deltas, strict=True):
            if span.char_end <= start:
                shift += delta
            elif span.char_start < end:
                hit = True
                break
            else:
                break
        out.append(None if hit else (start + shift, end + shift))
    return out
