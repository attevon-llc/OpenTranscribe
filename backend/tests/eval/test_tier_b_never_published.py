"""Tier B rows never reach a publishable artifact (#1076 SQ-E, the NAS Tier A/B rule)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
BASELINES = Path(__file__).resolve().parent / "baselines"


def _surface():
    sys.path.insert(0, str(SCRIPTS))
    try:
        from rag_bench import search_surface
    finally:
        sys.path.remove(str(SCRIPTS))
    return search_surface


def _row(corpus: str, tier: str) -> dict:
    return {
        "mode": "hybrid",
        "corpus": corpus,
        "license_tier": tier,
        "query_class": "all",
        "queries": 1,
        "unanswered": 0,
        "metrics": {"nDCG@10": 0.5},
    }


def test_a_tier_b_row_does_not_reach_metrics_md() -> None:
    table = _surface().render_tier_a_table(
        [_row("qmsum", "A"), _row("meetingbank", "B"), _row("elitr", "B"), _row("x", "")],
        ["nDCG@10"],
    )
    assert "qmsum" in table
    for banned in ("meetingbank", "elitr", "| x |"):
        assert banned not in table


def test_the_guard_trips_when_a_tier_b_row_is_planted_in_a_results_dir(tmp_path: Path) -> None:
    results = {"modes": {"hybrid": {"rows": [_row("meetingbank", "B")]}}}
    (tmp_path / "metrics.json").write_text(json.dumps(results))
    assert _tier_b_rows(tmp_path)


def test_no_committed_baseline_carries_a_tier_b_row() -> None:
    offenders = [
        str(p.relative_to(BASELINES))
        for p in BASELINES.glob("*/metrics.json")
        if _tier_b_rows(p.parent)
    ]
    assert offenders == []


def _tier_b_rows(directory: Path) -> list[dict]:
    data = json.loads((directory / "metrics.json").read_text())
    rows: list[dict] = []
    for mode in data.get("modes", {}).values():
        if isinstance(mode, dict):
            rows += mode.get("rows", [])
    rows += data.get("rows", [])
    return [r for r in rows if r.get("license_tier") == "B"]
