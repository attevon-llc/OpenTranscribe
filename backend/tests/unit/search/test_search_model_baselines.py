"""The numbers the model picker quotes equal the committed baselines they were copied from (#978 SM-E),
and the language-mix summary turns file counts into the card's suggestion."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.search import search_model_baselines as baselines
from app.services.search.space_overview import summarize_mix

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]


def _committed_ndcg10(source: str) -> tuple[str, float]:
    metrics = json.loads((_REPO / source).read_text())
    row = next(r for r in metrics["rows"] if r["query_class"] == "all")
    return metrics["index"]["embedding_models"][0], row["metrics"]["nDCG@10"]


@pytest.mark.parametrize("baseline", [baselines.ENGLISH_BASELINE, baselines.MULTILINGUAL_BASELINE])
def test_a_quoted_score_is_the_committed_one_for_the_model_it_names(baseline):
    model, score = _committed_ndcg10(baseline.source)
    assert baseline.model_name == model
    assert baseline.value == pytest.approx(score, abs=1e-6)


def test_the_multilingual_model_is_suggested_from_the_threshold_up_and_never_when_already_on_it():
    counts = [("en", 80), ("es", 20), (None, 500)]
    below = summarize_mix([("en", 81), ("es", 19)], multilingual=False)
    at = summarize_mix(counts, multilingual=False)
    on_multilingual = summarize_mix(counts, multilingual=True)

    assert below.non_english_percent == 19.0 and not below.suggest_multilingual
    assert at.non_english_percent == 20.0 and at.suggest_multilingual
    assert at.total_files == 600 and at.known_files == 100
    assert not on_multilingual.suggest_multilingual and on_multilingual.current_model_multilingual


def test_regional_english_counts_as_english_and_no_known_language_gives_no_percent():
    mix = summarize_mix([("en-GB", 10), ("EN", 5)], multilingual=False)
    none_known = summarize_mix([(None, 7)], multilingual=False)

    assert mix.non_english_files == 0
    assert none_known.non_english_percent is None and not none_known.suggest_multilingual
