"""Token normalisation for scoring: a thin wrapper over the repo's existing normaliser.

No new rules: ``score_earnings21_cpwer.normalize_token`` (lowercase, strip diacritics and
punctuation, keep apostrophes) is the one definition cpWER has been reported with in this repo,
so WER, cpWER, WSER and word alignment all see identical tokens. A raw word holding spaces is
split into several tokens that share its times and speaker; a word that normalises to nothing
(punctuation, a lone dash) is dropped.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from parity._reuse import earnings21_scorer


@dataclass(frozen=True, slots=True)
class Token:
    """A normalised, non-empty word with the timing and speaker of the raw word it came from."""

    text: str
    start: float | None
    end: float | None
    speaker: str | None


def normalize_text(raw: str) -> list[str]:
    """Normalised, non-empty tokens of one raw word (usually exactly one)."""
    normalise = earnings21_scorer().normalize_token
    return [tok for tok in (normalise(part) for part in raw.split()) if tok]


def tokenize(words: Iterable[tuple[str, float | None, float | None, str | None]]) -> list[Token]:
    """``(raw, start, end, speaker)`` tuples -> normalised tokens, order preserved."""
    return [
        Token(text, start, end, speaker)
        for raw, start, end, speaker in words
        for text in normalize_text(raw)
    ]
