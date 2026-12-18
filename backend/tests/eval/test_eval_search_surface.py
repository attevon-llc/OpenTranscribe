"""The search-surface quality and latency gate (#1076 S1), without a stack.

Covers the pieces that decide a verdict: file-level qrels and scoring, the Tier A-only
publishable table, the latency sampler, and the ratchet that fails a regression. The
run against a real index is pending a wave (it needs the corpus and OpenSearch).
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.eval.harness.file_qrels import FILE_MEASURES
from tests.eval.harness.file_qrels import file_run
from tests.eval.harness.file_qrels import gold_file_qrels
from tests.eval.harness.metrics import evaluate

pytestmark = [pytest.mark.unit]


def _rag_bench():
    scripts_dir = Path(__file__).resolve().parents[3] / "scripts" / "bench"
    sys.path.insert(0, str(scripts_dir))
    try:
        from rag_bench import parser
        from rag_bench import search_gate
        from rag_bench import search_surface
    finally:
        sys.path.remove(str(scripts_dir))
    return SimpleNamespace(parser=parser, gate=search_gate, surface=search_surface)


def _files(n: int) -> list[str]:
    return [f"f{i:03d}" for i in range(n)]


def _needs_pytrec_eval() -> None:
    """``evaluate`` scores through pytrec_eval, which is eval-only, as in ``test_eval_metrics``.

    Its callers are ``host_venv_only``: the gate image never carries the package, so the container
    gate deselects them, and this skip only fires in a host venv or CI without requirements-eval.txt.
    """
    pytest.importorskip(
        "pytrec_eval",
        reason="pytrec_eval_terrier is eval-only (licence); pip install -r requirements-eval.txt",
    )


class TestFileQrels:
    def test_gold_files_are_the_distinct_span_files_present_in_the_index(self) -> None:
        judged = gold_file_qrels(["a", "b", "a", "gone"], {"a", "b", "c"})
        assert judged == {"a": 1, "b": 1}

    def test_a_query_whose_gold_files_are_all_unindexed_has_no_judgements(self) -> None:
        assert gold_file_qrels(["gone"], {"a"}) == {}

    def test_file_run_keeps_page_order_and_drops_repeats(self) -> None:
        run = file_run(["x", "y", "x", "z"])
        assert [doc.doc_id for doc in sorted(run, key=lambda d: -d.score)] == ["x", "y", "z"]

    @pytest.mark.host_venv_only
    def test_scores_use_the_file_measure_set_with_known_values(self) -> None:
        _needs_pytrec_eval()
        ranked = _files(60)
        gold_rank_3 = {ranked[2]: 1}  # third file: MRR 1/3, nDCG@10 1/log2(4) = 0.5
        gold_rank_55 = {ranked[54]: 1}  # beyond rank 50: R@50 = 0, nDCG@10 = 0
        result = evaluate(
            {"q1": gold_rank_3, "q2": gold_rank_55},
            {"q1": file_run(ranked), "q2": file_run(ranked)},
            measures=FILE_MEASURES,
        )
        assert result.per_query["q1"]["MRR"] == pytest.approx(1 / 3)
        assert result.per_query["q1"]["nDCG@10"] == pytest.approx(0.5)
        assert result.per_query["q1"]["R@50"] == 1.0
        assert result.per_query["q2"]["R@50"] == 0.0
        assert result.per_query["q2"]["nDCG@10"] == 0.0
        assert set(result.aggregate) == set(FILE_MEASURES)

    @pytest.mark.host_venv_only
    def test_an_unanswered_query_scores_zero_not_missing(self) -> None:
        _needs_pytrec_eval()
        result = evaluate({"q": {"a": 1}}, {}, measures=FILE_MEASURES)
        assert result.per_query["q"] == {"nDCG@10": 0.0, "R@50": 0.0, "MRR": 0.0}
        assert result.unanswered == ["q"]


class TestPublishableTable:
    def test_only_tier_a_rows_are_listed(self) -> None:
        mod = _rag_bench()
        rows = [
            {
                "mode": "hybrid",
                "corpus": corpus,
                "license_tier": tier,
                "query_class": "all",
                "queries": 3,
                "unanswered": 0,
                "metrics": {"nDCG@10": 0.5},
            }
            for corpus, tier in (("qmsum", "A"), ("internal-b", "B"))
        ]
        table = mod.surface.render_tier_a_table(rows, ["nDCG@10"])
        assert "qmsum" in table
        assert "internal-b" not in table


class TestLatencySampler:
    def test_every_mode_and_shape_is_sampled_the_requested_number_of_times(self) -> None:
        mod = _rag_bench()
        calls: list[tuple[str, int, str]] = []

        def search(query, *, page, page_size, search_mode):
            calls.append((query, page, search_mode))

        out = mod.surface.measure_latency(search, ["q1", "q2"], samples=4, workers=1)

        assert set(out["modes"]) == {"keyword", "hybrid"}
        for shapes in out["modes"].values():
            assert set(shapes) == {"page1", "page5", "deep", "browse"}
            assert all(stats["samples"] == 4 for stats in shapes.values())
        assert sum(1 for q, _, _ in calls if q == "") == 4 * 2  # browse, per mode
        assert {p for _, p, _ in calls} == {1, 5, 20}


def _metrics(per_query: dict[str, float], mode: str = "hybrid") -> dict:
    return {
        "modes": {
            mode: {
                "per_query": [
                    {"query_id": qid, "scores": {"nDCG@10": score}}
                    for qid, score in per_query.items()
                ]
            }
        }
    }


class TestGate:
    def test_a_consistent_ndcg_drop_fails(self) -> None:
        gate = _rag_bench().gate
        before = {f"q{i}": 0.6 for i in range(40)}
        after = dict.fromkeys(before, 0.5)
        problems = gate.quality_violations(_metrics(before), _metrics(after))
        assert len(problems) == 1
        assert "excludes 0" in problems[0]

    def test_noise_around_zero_passes(self) -> None:
        gate = _rag_bench().gate
        before = {f"q{i}": 0.5 for i in range(40)}
        after = {qid: 0.5 + (0.2 if i % 2 else -0.2) for i, qid in enumerate(before)}
        assert gate.quality_violations(_metrics(before), _metrics(after)) == []

    def test_an_improvement_passes(self) -> None:
        gate = _rag_bench().gate
        before = {f"q{i}": 0.4 for i in range(20)}
        after = dict.fromkeys(before, 0.5)
        assert gate.quality_violations(_metrics(before), _metrics(after)) == []

    def test_different_query_sets_cannot_be_compared(self) -> None:
        gate = _rag_bench().gate
        problems = gate.quality_violations(_metrics({"a": 0.5}), _metrics({"b": 0.5}))
        assert "different queries" in problems[0]

    def test_p95_regression_over_fifteen_percent_fails_and_under_passes(self) -> None:
        gate = _rag_bench().gate
        base = {"modes": {"hybrid": {"page1": {"p95": 100.0}}}}
        assert gate.latency_violations(base, {"modes": {"hybrid": {"page1": {"p95": 114.0}}}}) == []
        problems = gate.latency_violations(base, {"modes": {"hybrid": {"page1": {"p95": 116.0}}}})
        assert len(problems) == 1
        assert "+16%" in problems[0]

    def test_a_shape_the_run_did_not_measure_fails(self) -> None:
        gate = _rag_bench().gate
        base = {"modes": {"keyword": {"browse": {"p95": 10.0}}}}
        assert "not measured" in gate.latency_violations(base, {"modes": {}})[0]


def test_the_surface_flags_default_to_the_chat_benchmark() -> None:
    parser = _rag_bench().parser.build_parser()
    args = parser.parse_args([])
    assert (args.surface, args.latency, args.gate_against, args.slo) == ("chat", 0, None, None)
    args = parser.parse_args(
        ["--surface", "search", "--latency", "30", "--gate-against", "search-surface-w0"]
    )
    assert (args.surface, args.latency, args.gate_against) == ("search", 30, "search-surface-w0")
