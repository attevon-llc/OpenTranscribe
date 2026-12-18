"""Committed retrieval numbers the model picker quotes (#978 SM-E).

The org-admin card says "the multilingual model scored X against Y on MIRACL-es". Those numbers
are copied here from the baselines checked into ``backend/tests/eval/baselines`` and are NEVER
measured live; ``tests/unit/search/test_search_model_baselines.py`` reads those files and fails when a
value here drifts from them, so a re-measured baseline cannot leave a stale claim in the UI.
"""

from __future__ import annotations

from typing import NamedTuple


class Baseline(NamedTuple):
    """One model's committed score on one benchmark."""

    model_name: str
    benchmark: str
    metric: str
    value: float
    source: str


ENGLISH_MODEL = "huggingface/sentence-transformers/all-MiniLM-L6-v2"
MULTILINGUAL_MODEL = "huggingface/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

ENGLISH_BASELINE = Baseline(
    ENGLISH_MODEL,
    "MIRACL-es (Tier A)",
    "nDCG@10",
    0.657036,
    "backend/tests/eval/baselines/miracl-es-english/metrics.json",
)
MULTILINGUAL_BASELINE = Baseline(
    MULTILINGUAL_MODEL,
    "MIRACL-es (Tier A)",
    "nDCG@10",
    0.761801,
    "backend/tests/eval/baselines/miracl-es-multilingual/metrics.json",
)

#: Share of known-language files that are not English from which the card suggests the
#: multilingual model.
SUGGEST_NON_ENGLISH_PERCENT = 20.0
