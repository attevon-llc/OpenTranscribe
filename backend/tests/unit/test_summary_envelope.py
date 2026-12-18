"""The summary envelope: six known keys guaranteed, nothing the model wrote lost (plan 10.2).

The property tests draw their inputs from a seeded ``random.Random`` rather than a property-test
library (none is pinned in this repo): the seeds are parametrized, so a failure names its seed
and reruns identically.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path

import pytest

from app.services.summaries.summary_envelope import ENVELOPE_KEYS
from app.services.summaries.summary_envelope import ensure_envelope
from app.services.summaries.summary_envelope import ordered_sections

SHAPES = Path(__file__).resolve().parents[1] / "fixtures" / "summary_shapes"

_EMPTY_KIND = {
    "bluf": str,
    "brief_summary": str,
    "key_decisions": list,
    "action_items": list,
    "follow_up_items": list,
    "speakers_analysis": list,
}
_EXTRA_KEYS = ["qa", "Questions", "agenda", "mood", "x_notes", "content_type_detected", "metadata"]


def _summary_for(seed: int) -> dict:
    """A summary missing a random subset of the known keys, with random extras and None values."""
    rng = random.Random(seed)  # noqa: S311 - reproducible test data, not crypto
    summary: dict = {}
    for key in ENVELOPE_KEYS:
        roll = rng.random()
        if roll < 0.4:
            continue
        if roll < 0.5:
            summary[key] = None
        else:
            summary[key] = rng.choice(["text", ["a", {"b": 1}], [], "", {"nested": [1, 2]}])
    for extra in rng.sample(_EXTRA_KEYS, rng.randint(0, len(_EXTRA_KEYS))):
        summary[extra] = {"model": "m"} if extra == "metadata" else [rng.randint(0, 9)]
    return summary


SEEDS = list(range(200))


@pytest.mark.parametrize("seed", SEEDS)
def test_every_key_the_model_emitted_survives_and_the_six_are_present(seed):
    summary = _summary_for(seed)
    result = ensure_envelope(summary)

    assert set(result) >= set(summary)
    assert set(result) >= set(ENVELOPE_KEYS)
    for key in ENVELOPE_KEYS:
        if summary.get(key) is None:
            assert result[key] == _EMPTY_KIND[key]()


@pytest.mark.parametrize("seed", SEEDS)
def test_a_present_value_is_never_rewritten_and_the_input_is_never_mutated(seed):
    summary = _summary_for(seed)
    before = copy.deepcopy(summary)
    result = ensure_envelope(summary)

    assert summary == before
    for key, value in summary.items():
        if key == "metadata":
            continue
        if value is not None:
            assert result[key] is value


@pytest.mark.parametrize("seed", SEEDS)
def test_envelope_filled_names_exactly_the_keys_that_were_synthesized(seed):
    summary = _summary_for(seed)
    result = ensure_envelope(summary)

    expected = [k for k in ENVELOPE_KEYS if summary.get(k) is None]
    assert result["metadata"]["envelope_filled"] == expected


@pytest.mark.parametrize("seed", SEEDS)
def test_applying_it_twice_changes_nothing(seed):
    once = ensure_envelope(_summary_for(seed))
    assert ensure_envelope(once) == once


def test_the_parsers_metadata_is_kept_beside_the_record():
    result = ensure_envelope({"metadata": {"provider": "vllm", "usage_tokens": 9}, "bluf": "b"})

    assert result["metadata"]["provider"] == "vllm"
    assert result["metadata"]["usage_tokens"] == 9
    assert result["metadata"]["envelope_filled"] == [
        "brief_summary",
        "key_decisions",
        "action_items",
        "follow_up_items",
        "speakers_analysis",
    ]


def test_a_complete_summary_records_an_empty_filled_list():
    full = {k: _EMPTY_KIND[k]() or ("x" if _EMPTY_KIND[k] is str else ["x"]) for k in ENVELOPE_KEYS}

    assert ensure_envelope(full)["metadata"]["envelope_filled"] == []


def test_two_results_never_share_a_synthesized_list():
    first = ensure_envelope({})
    second = ensure_envelope({})
    first["action_items"].append("x")

    assert second["action_items"] == []


# --- ordered_sections: the shared reading order, held to the fixtures the UI test also reads ----


def _shape(name: str) -> dict:
    shape: dict = json.loads((SHAPES / f"{name}.json").read_text(encoding="utf-8"))
    return shape


@pytest.mark.parametrize("name", sorted(p.stem for p in SHAPES.glob("*.json")))
def test_ordered_sections_match_the_shared_fixture(name):
    shape = _shape(name)

    got = [[s.key, s.title, s.known] for s in ordered_sections(shape["summary"])]

    assert got == shape["sections"]


def test_the_shared_fixtures_exist_and_cover_the_qa_panel_shape():
    names = {p.stem for p in SHAPES.glob("*.json")}
    assert {"full_envelope", "qa_panel", "unknown_order_and_filler"} <= names


def test_an_envelope_filler_prints_no_empty_heading():
    sections = ordered_sections(ensure_envelope({"bluf": "only this"}))

    assert [s.key for s in sections] == ["bluf"]


def test_metadata_and_the_detected_content_type_are_never_sections():
    sections = ordered_sections({"bluf": "b", "metadata": {"a": 1}, "content_type_detected": "x"})

    assert [s.key for s in sections] == ["bluf"]
