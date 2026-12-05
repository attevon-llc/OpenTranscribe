"""Seeded, deterministic typo perturbation for the ``typo`` query class (#1076 SQ-E).

One edit per content word longer than ``MIN_WORD_LENGTH - 1`` characters: an adjacent
transposition, a substitution or a deletion. The same ``(text, seed)`` always gives the
same output, so a typo run is reproducible and its gold stays the clean query's gold.
"""

from __future__ import annotations

import random
import string

#: Words of this many characters or fewer are left alone (the plan's "longer than 4").
UNTOUCHED_MAX_LENGTH = 4
EDITS = ("transpose", "substitute", "delete")


def _edit_word(word: str, rng: random.Random) -> str:
    edit = rng.choice(EDITS)
    if edit == "transpose":
        # Only positions whose neighbours differ change the word; fall through otherwise.
        positions = [i for i in range(len(word) - 1) if word[i] != word[i + 1]]
        if positions:
            i = rng.choice(positions)
            return word[:i] + word[i + 1] + word[i] + word[i + 2 :]
        edit = "delete"
    i = rng.randrange(len(word))
    if edit == "delete":
        return word[:i] + word[i + 1 :]
    replacement = rng.choice([c for c in string.ascii_lowercase if c != word[i].lower()])
    return word[:i] + replacement + word[i + 1 :]


def perturb_query(text: str, seed: int) -> str:
    """The query with one seeded edit in every word longer than 4 characters."""
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not crypto
    return " ".join(
        _edit_word(word, rng) if len(word) > UNTOUCHED_MAX_LENGTH and word.isalpha() else word
        for word in text.split()
    )
