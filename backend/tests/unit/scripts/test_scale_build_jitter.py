"""Clone de-duplication: names, sentences, vectors, canaries and time (plan 7.3 / 7.6)."""

from __future__ import annotations

import math
import re

import pytest

from app.scripts.scale_dataset import jitter
from app.scripts.scale_dataset.population import Population

POP = Population.load()


def test_entity_map_is_deterministic_distinct_and_per_clone() -> None:
    names = ["Ann Lee", "Bo Chen", "Cy Dunn"]
    a = jitter.entity_map("ds", "1.1", names)
    assert a == jitter.entity_map("ds", "1.1", names)
    assert len(set(a.values())) == 3
    assert a != jitter.entity_map("ds", "1.2", names)
    assert not set(a) & set(a.values())


def test_substitute_replaces_whole_words_longest_first() -> None:
    mapping = {"Ann": "Wren", "Ann Lee": "Wren Vance"}
    assert jitter.substitute("Ann Lee spoke. Annabel did not. Ann left.", mapping) == (
        "Wren Vance spoke. Annabel did not. Wren left."
    )
    assert jitter.substitute("nothing here", {}) == "nothing here"


def test_sentence_jitter_is_deterministic_and_keyed_by_the_sentence() -> None:
    text = " ".join(f"Item number {i} is complete." for i in range(200))
    out = jitter.jitter_text(text, "ds", "1.1")
    assert out == jitter.jitter_text(text, "ds", "1.1")
    assert out != text  # some sentences changed
    assert out != jitter.jitter_text(text, "ds", "1.2")
    one = "Item number 7 is complete."
    assert jitter.jitter_text(one, "ds", "1.1") in out  # the same sentence changes the same way


def test_canary_is_unique_per_file_and_one_searchable_token() -> None:
    a = jitter.canary_phrase("ds", "uuid-a")
    assert a == jitter.canary_phrase("ds", "uuid-a")
    assert a != jitter.canary_phrase("ds", "uuid-b")
    assert a != jitter.canary_phrase("other", "uuid-a")
    assert re.fullmatch(r"cnry[0-9a-f]{12}", a)


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_vector_jitter_renormalises_to_unit_length() -> None:
    v = [1.0] + [0.0] * 383
    out = jitter.jitter_vector(v, "ds", "doc")
    assert math.isclose(math.sqrt(sum(x * x for x in out)), 1.0, rel_tol=1e-9)
    assert len(out) == 384


def test_vector_jitter_uses_sigma_0_02_and_is_deterministic() -> None:
    dim = 384
    v = [1.0 / math.sqrt(dim)] * dim
    out = jitter.jitter_vector(v, "ds", "doc")
    assert out == jitter.jitter_vector(v, "ds", "doc")
    assert out != jitter.jitter_vector(v, "ds", "doc2")
    assert out != jitter.jitter_vector(v, "other", "doc")
    # Noise of sigma 0.02 on 384 components has norm about 0.39, so cosine to the source is
    # about 1 / sqrt(1 + 0.39**2) = 0.93; far from identical, still close.
    assert 0.90 <= _cos(v, out) <= 0.96
    assert jitter.VECTOR_SIGMA == 0.02


def test_no_two_clones_of_one_vector_coincide() -> None:
    v = [1.0 / math.sqrt(384)] * 384
    assert len({tuple(jitter.jitter_vector(v, "ds", f"clone{i}")) for i in range(20)}) == 20


def test_spread_time_stays_in_the_window_on_a_workday_rhythm() -> None:
    times = [jitter.spread_time(POP, "ds", 1 + i // 20, 1 + i % 20) for i in range(2000)]
    assert all(
        t < POP.anchor
        and (POP.anchor - t).days <= POP.window_days
        and t.tzinfo == POP.anchor.tzinfo
        for t in times
    )
    weekday = sum(t.weekday() < 5 for t in times) / len(times)
    workhours = sum(9 <= t.hour <= 17 for t in times) / len(times)
    assert weekday > 0.9  # a weekday is 5x as likely as a weekend day
    assert workhours > 0.8
    assert len({t.date() for t in times}) > 150  # spread over the year, not bunched
    assert times == [jitter.spread_time(POP, "ds", 1 + i // 20, 1 + i % 20) for i in range(2000)]


def test_name_pool_is_large_enough_for_any_clone() -> None:
    names = [f"n{i}" for i in range(60)]
    assert len(set(jitter.entity_map("ds", "k", names).values())) == 60
    with pytest.raises(RuntimeError, match="exhausted"):
        jitter.entity_map("ds", "k", [f"n{i}" for i in range(2000)])
