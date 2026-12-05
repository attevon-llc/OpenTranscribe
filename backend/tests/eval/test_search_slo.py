"""The absolute-SLO check and the gate's trustworthiness, without a stack (#1076 SQ-E)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
SLO_FILE = Path(__file__).resolve().parent / "slo" / "search.json"


@pytest.fixture
def rag_bench():
    sys.path.insert(0, str(SCRIPTS))
    try:
        from rag_bench import query_classes
        from rag_bench import scoring
        from rag_bench import search_gate
        from rag_bench import search_surface
        from rag_bench import slo
    finally:
        sys.path.remove(str(SCRIPTS))
    from types import SimpleNamespace

    return SimpleNamespace(
        qc=query_classes, scoring=scoring, gate=search_gate, surface=search_surface, slo=slo
    )


def _latency(p95: float) -> dict:
    return {
        "modes": {
            "keyword": {"page1": {"p95": p95}},
            "hybrid": {"page1": {"p95": p95}, "page5": {"p95": p95}},
        },
        "shapes": {n: {"p95": p95} for n in ("facets", "suggest", "didyoumean", "infile")},
    }


class TestSlo:
    def test_over_budget_is_a_violation_and_under_budget_is_clean(self, rag_bench) -> None:
        budgets = json.loads(SLO_FILE.read_text())
        assert rag_bench.slo.slo_violations(budgets, _latency(10.0)) == []
        problems = rag_bench.slo.slo_violations(budgets, _latency(10_000.0))
        assert len(problems) == 7  # every budgeted shape
        assert all("exceeds" in p for p in problems)

    def test_exactly_at_budget_passes(self, rag_bench) -> None:
        budgets = {"modes": {"hybrid": {"page1": {"p95": 350}}}}
        assert rag_bench.slo.slo_violations(budgets, _latency(350.0)) == []

    def test_a_budgeted_shape_that_was_not_measured_fails(self, rag_bench) -> None:
        budgets = json.loads(SLO_FILE.read_text())
        problems = rag_bench.slo.slo_violations(budgets, {"modes": {}})
        assert problems and all("not measured" in p for p in problems)

    def test_the_budget_file_matches_what_the_gate_measures(self, rag_bench) -> None:
        budgets = json.loads(SLO_FILE.read_text())
        shapes = {s for mode in budgets["modes"].values() for s in mode}
        assert shapes <= {"page1", "page5", "browse", "deep", "syntax"}


class TestGateTrust:
    """The gate must fail a real regression and pass an unchanged re-run."""

    def test_identical_runs_pass_both_checks(self, rag_bench) -> None:
        per_query = [{"query_id": f"q{i}", "scores": {"nDCG@10": (i % 5) / 4}} for i in range(60)]
        metrics = {"modes": {"hybrid": {"per_query": per_query}}}
        latency = {"modes": {"hybrid": {"page1": {"p95": 100.0}}}}
        assert rag_bench.gate.quality_violations(metrics, metrics) == []
        assert rag_bench.gate.latency_violations(latency, latency) == []

    def test_a_small_but_consistent_drop_is_caught(self, rag_bench) -> None:
        before = {
            "modes": {
                "keyword": {
                    "per_query": [
                        {"query_id": f"q{i}", "scores": {"nDCG@10": 0.5}} for i in range(80)
                    ]
                }
            }
        }
        after = {
            "modes": {
                "keyword": {
                    "per_query": [
                        {"query_id": f"q{i}", "scores": {"nDCG@10": 0.5 - (0.03 if i % 4 else 0.0)}}
                        for i in range(80)
                    ]
                }
            }
        }
        assert len(rag_bench.gate.quality_violations(before, after)) == 1

    def test_a_p95_regression_measured_from_real_samples_fails(self, rag_bench) -> None:
        samples = [10.0] * 95 + [20.0] * 5
        slow = [x * 1.5 for x in samples]
        base = {"modes": {"hybrid": {"page1": rag_bench.scoring.latency_summary(samples, 1)}}}
        run = {"modes": {"hybrid": {"page1": rag_bench.scoring.latency_summary(slow, 1)}}}
        assert rag_bench.gate.latency_violations(base, base) == []
        assert len(rag_bench.gate.latency_violations(base, run)) == 1

    def test_a_missing_latency_shape_in_a_new_baseline_does_not_hide_a_slow_one(
        self, rag_bench
    ) -> None:
        base = {"modes": {"hybrid": {"deep": {"p95": 50.0}}}}
        assert rag_bench.gate.latency_violations(base, {"modes": {"hybrid": {}}})


class TestOperatorClassScoring:
    def test_a_missed_gold_file_scores_recall_below_one_and_fails(self, rag_bench) -> None:
        precision, recall = rag_bench.qc.set_precision_recall({"a", "b"}, {"a"})
        assert (precision, recall) == (1.0, 0.5)
        problems = rag_bench.qc.operator_violations({"q": {"a", "b"}}, {"q": {"a"}})
        assert len(problems) == 1 and "recall 0.500" in problems[0]

    def test_an_extra_file_fails_on_precision(self, rag_bench) -> None:
        assert rag_bench.qc.operator_violations({"q": {"a"}}, {"q": {"a", "x"}})

    def test_exact_match_passes_and_an_unanswered_query_fails(self, rag_bench) -> None:
        assert rag_bench.qc.operator_violations({"q": {"a"}}, {"q": {"a"}}) == []
        assert rag_bench.qc.operator_violations({"q": {"a"}}, {})

    def test_an_empty_gold_set_requires_an_empty_result(self, rag_bench) -> None:
        assert rag_bench.qc.operator_violations({"q": set()}, {"q": set()}) == []
        assert rag_bench.qc.operator_violations({"q": set()}, {"q": {"x"}})
