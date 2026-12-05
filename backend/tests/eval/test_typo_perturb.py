"""The typo query class's perturbation is deterministic and a single edit (#1076 SQ-E)."""

from __future__ import annotations

import pytest

from tests.eval.harness.typo_perturb import perturb_query

pytestmark = [pytest.mark.unit]

QUERY = "what did the committee decide about budget allocation for the new project"


def _edit_distance_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) == len(b):
        diffs = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        return (
            len(diffs) == 2
            and diffs[1] == diffs[0] + 1
            and a[diffs[0]] == b[diffs[1]]
            and (a[diffs[1]] == b[diffs[0]])
        )
    short, long_ = sorted((a, b), key=len)
    return len(long_) - len(short) == 1 and any(
        long_[:i] + long_[i + 1 :] == short for i in range(len(long_))
    )


def test_same_seed_same_output_and_different_seeds_differ() -> None:
    assert perturb_query(QUERY, 7) == perturb_query(QUERY, 7)
    assert len({perturb_query(QUERY, seed) for seed in range(10)}) > 1


def test_every_long_word_is_changed_within_edit_distance_one() -> None:
    out = perturb_query(QUERY, 3).split()
    clean = QUERY.split()
    assert len(out) == len(clean)
    for before, after in zip(clean, out, strict=True):
        if len(before) > 4:
            assert after != before
        assert _edit_distance_at_most_one(before, after), (before, after)


def test_short_words_are_untouched() -> None:
    assert perturb_query("the new job for all", 1) == "the new job for all"
    assert perturb_query("exact", 1) != "exact"  # five characters is long enough


def test_a_repeated_letter_word_still_changes() -> None:
    for seed in range(30):
        assert perturb_query("bookkeeper", seed) != "bookkeeper"
