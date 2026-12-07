"""Word timings for ``GET /files/{uuid}/segments?include=words``.

Each word becomes ``[start_s, end_s, char_start, char_end]`` with the character range indexing
the segment text **as the reader receives it**, so the client highlights a word by slicing the
text it already has. Offsets are found in the stored text, in order, then moved through the
reader's masks; words inside a mask are dropped. Anything that cannot be shown to index the
returned text exactly gives ``None`` (a user edit, a mismatch), never a guess. ``score`` is the
recogniser's confidence for the word (0 to 1), or ``None`` when none was stored.
"""

from __future__ import annotations

from typing import Any

from app.schemas.transcript import TranscriptSegment
from app.schemas.transcript import TranscriptSegmentWithWords
from app.services.redaction.spans import shift_offsets_through_masks


def _stored_offsets(text: str, words: list[dict[str, Any]]) -> list[tuple[int, int]] | None:
    """Strict in-order location of each word in ``text``; None when one is not found."""
    cursor = 0
    found: list[tuple[int, int]] = []
    for word in words:
        token = str(word.get("word", "")).strip()
        idx = text.find(token, cursor) if token else -1
        if idx < 0:
            return None
        found.append((idx, idx + len(token)))
        cursor = idx + len(token)
    return found


def wire_words(
    stored_text: str,
    words: list[dict[str, Any]] | None,
    returned_text: str,
    applied_redactions: list[Any] | None,
    style: str,
) -> list[tuple[float, float, int, int, float | None]] | None:
    """The segment's words as ``(start_s, end_s, char_start, char_end, score)``, or None.

    Args:
        stored_text: The segment text as stored (before masking).
        words: The stored word dicts (``word``, ``start``, ``end``, ``score``), or None.
        returned_text: The text sent to this reader (masked when redaction applies).
        applied_redactions: The spans masking applied to ``stored_text`` for this reader.
        style: The mask style in effect.
    """
    if not words:
        return None
    located = _stored_offsets(stored_text, words)
    if located is None:
        return None
    moved = shift_offsets_through_masks(stored_text, applied_redactions or [], style, located)
    out: list[tuple[float, float, int, int, float | None]] = []
    for word, (orig, shifted) in zip(words, zip(located, moved, strict=True), strict=True):
        if shifted is None:
            continue
        if returned_text[shifted[0] : shifted[1]] != stored_text[orig[0] : orig[1]]:
            return None
        start, end = word.get("start"), word.get("end")
        if start is None or end is None:
            continue
        score = word.get("score")
        out.append(
            (
                float(start),
                float(end),
                shifted[0],
                shifted[1],
                float(score) if score is not None else None,
            )
        )
    return out


def with_words(
    stored: list[Any], formatted: list[TranscriptSegment], redaction_cfg: Any
) -> list[TranscriptSegmentWithWords]:
    """Pair each formatted segment with the word timings of the stored row it came from."""
    enabled = redaction_cfg is not None and getattr(redaction_cfg, "enabled", False)
    style = str(redaction_cfg.style) if enabled else "label"
    return [
        TranscriptSegmentWithWords.model_validate(
            {
                **seg.model_dump(),
                "words": wire_words(row.text, row.words, seg.text, seg.redactions, style),
                "words_not_realigned": row.words == [],
            }
        )
        for row, seg in zip(stored, formatted, strict=True)
    ]
