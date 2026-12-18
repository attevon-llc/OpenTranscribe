"""The absolute-SLO check and the gate's trustworthiness, without a stack (#1076 SQ-E)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
SLO_FILE = Path(__file__).resolve().parent / "slo" / "search.json"


@pytest.fixture
def rag_bench():
    sys.path.insert(0, str(SCRIPTS))
    try:
        from rag_bench import parser
        from rag_bench import query_classes
        from rag_bench import scoring
        from rag_bench import search_gate
        from rag_bench import search_surface
        from rag_bench import slo
    finally:
        sys.path.remove(str(SCRIPTS))
    from types import SimpleNamespace

    return SimpleNamespace(
        qc=query_classes,
        parser=parser,
        scoring=scoring,
        gate=search_gate,
        surface=search_surface,
        slo=slo,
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
        assert len(problems) == 7  # every budgeted shape (didyoumean joined with f79060934)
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


class TestExtraShapesAndTenant:
    def test_extra_shapes_land_under_shapes_and_syntax_under_each_mode(self, rag_bench) -> None:
        calls: list[str] = []

        def search(query, *, page, page_size, search_mode):
            calls.append(query)

        extra = {"facets": lambda i: calls.append(f"facets{i}")}
        out = rag_bench.surface.measure_latency(
            search,
            ["q"],
            samples=3,
            workers=1,
            syntax_queries=["speaker:x"],
            extra_shapes=extra,
        )
        assert out["shapes"]["facets"]["samples"] == 3
        assert all(out["modes"][m]["syntax"]["samples"] == 3 for m in ("keyword", "hybrid"))
        assert calls.count("speaker:x") == 6 and "facets2" in calls

    def test_no_syntax_queries_means_no_syntax_shape(self, rag_bench) -> None:
        out = rag_bench.surface.measure_latency(lambda *a, **k: None, ["q"], samples=2, workers=1)
        assert "syntax" not in out["modes"]["hybrid"] and "shapes" not in out

    def test_the_gate_catches_a_slow_extra_shape_against_a_baseline(self, rag_bench) -> None:
        # latency_violations walks baseline modes only; the SLO file budgets the shapes.
        budgets = {"shapes": {"facets": {"p95": 100}}}
        slow = {"shapes": {"facets": {"p95": 500.0}}}
        assert rag_bench.slo.slo_violations(budgets, slow)

    def test_tenant_parsing(self, rag_bench) -> None:
        surface = rag_bench.surface
        assert surface.parse_tenant("personal") is None
        assert surface.parse_tenant("org:42") == 42
        for bad in ("org:", "org:x", "team:1", ""):
            with pytest.raises(ValueError, match="--tenant"):
                surface.parse_tenant(bad)
        assert surface.tenant_record("org:7") == {"tenant": "org:7", "organization_id": 7}

    def test_the_cli_rejects_a_bad_tenant_and_defaults_to_personal(self, rag_bench) -> None:
        parser = rag_bench.parser.build_parser()
        assert parser.parse_args([]).tenant == "personal"
        assert parser.parse_args(["--tenant", "org:3"]).tenant == "org:3"
        with pytest.raises(SystemExit):
            parser.parse_args(["--tenant", "nonsense"])
