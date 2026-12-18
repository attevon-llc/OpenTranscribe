"""The scored region: the trap that turns a fine run into a fake catastrophe.

A reference can label far more audio than the hypothesis covers (the Karpathy reference labels a
66-minute video; the clip is its first 10 minutes), and AMI ``TS3007c`` is annotated 10 s past its
audio. Scoring the whole reference then reports ~85% missed speech (DER ~0.86 for BOTH engines) and
reads as a catastrophic regression. Every scorer therefore crops BOTH sides to
``effective_region``: the reference's ``scored_region`` clipped to the hypothesis audio duration.
"""

from __future__ import annotations

from typing import cast

from parity.normalize import Token


def effective_region(scored: tuple[float, float], duration_s: float | None) -> tuple[float, float]:
    """Intersect the reference's scored region with ``[0, duration_s]`` when the duration is known."""
    lo, hi = scored
    if duration_s is not None:
        hi = min(hi, duration_s)
    lo = max(lo, 0.0)
    if hi <= lo:
        raise ValueError(f'empty scored region: {scored} against hypothesis duration {duration_s}')
    return lo, hi


def _midpoint(tok: Token) -> float | None:
    if tok.start is None:
        return None
    return cast(float | None, (tok.start + (tok.end if tok.end is not None else tok.start)) / 2.0)


def crop_tokens(tokens: list[Token], region: tuple[float, float]) -> list[Token]:
    """Keep tokens whose midpoint lies in ``[lo, hi)``.

    An untimed token takes the midpoint of the nearest timed token before it (after it, if it
    leads), so an ``um`` stays with its neighbours. With no timed token at all nothing can be
    cropped and the list is returned whole.
    """
    lo, hi = region
    mids = [_midpoint(t) for t in tokens]
    timed = [m for m in mids if m is not None]
    if not timed:
        return list(tokens)
    carry = timed[0]
    kept: list[Token] = []
    for tok, mid in zip(tokens, mids, strict=True):
        if mid is None:
            mid = carry
        carry = mid
        if lo <= mid < hi:
            kept.append(tok)
    return kept
