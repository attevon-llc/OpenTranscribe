"""Word alignment and per-word timing deltas.

There is no library that aligns two word streams *and* carries per-word times for this purpose
(``meeteval`` aligns for error counting but does not hand back matched, timed pairs;
``pyannote.metrics`` is segment-level), so the alignment is custom, and deliberately small:
:class:`difflib.SequenceMatcher` over the normalised token strings with ``autojunk=False``
(stdlib, deterministic). It is the same method as diar-native's ``asr_timestamp_spike.py``,
which the word-timing numbers this gate protects were first measured with, so results stay
comparable. Only identical tokens are paired: a substituted word has no meaningful timing
partner. WER itself is NOT taken from this alignment (see ``asr_metrics``: meeteval's optimal
edit distance), so alignment quirks cannot move the error rate.
"""

from __future__ import annotations

from difflib import SequenceMatcher

from parity.normalize import Token


def align_words(ref: list[Token], hyp: list[Token]) -> list[tuple[int, int]]:
    """Index pairs ``(ref_i, hyp_j)`` of tokens matched in order, ascending in both."""
    matcher = SequenceMatcher(a=[t.text for t in ref], b=[t.text for t in hyp], autojunk=False)
    return [
        (block.a + k, block.b + k)
        for block in matcher.get_matching_blocks()
        for k in range(block.size)
    ]


def timing_deltas(
    ref: list[Token], hyp: list[Token], pairs: list[tuple[int, int]]
) -> tuple[list[float], list[float]]:
    """Signed ``hyp - ref`` start and end deltas (seconds) over matched pairs.

    A pair contributes to the start list only when both starts exist, and to the end list only
    when both ends exist, so untimed reference words reduce coverage instead of polluting error.
    Deltas are rounded to microseconds so threshold comparisons ignore float noise.
    """
    starts: list[float] = []
    ends: list[float] = []
    for i, j in pairs:
        r, h = ref[i], hyp[j]
        if r.start is not None and h.start is not None:
            starts.append(round(h.start - r.start, 6))
        if r.end is not None and h.end is not None:
            ends.append(round(h.end - r.end, 6))
    return starts, ends
