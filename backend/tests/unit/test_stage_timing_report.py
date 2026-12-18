"""scripts/bench/stage_timing_report.py aggregates the persisted stage records per stage (#1171)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

TOOL = Path(__file__).resolve().parents[3] / "scripts" / "bench" / "stage_timing_report.py"
spec = importlib.util.spec_from_file_location("stage_timing_report_under_test", TOOL)
assert spec is not None and spec.loader is not None
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def _rec(stage: str, ms: int, at: str, outcome: str = "success", rtf: float | None = None) -> dict:
    return {"stage": stage, "duration_ms": ms, "started_at": at, "outcome": outcome, "rtf": rtf}


def test_summarize_groups_by_stage_in_start_order():
    rows = tool.summarize(
        [
            _rec("asr", 10_000, "2026-01-01T00:00:05", rtf=30.0),
            _rec("preprocess", 1_000, "2026-01-01T00:00:00"),
            _rec("asr", 20_000, "2026-01-01T00:01:00", outcome="failure", rtf=10.0),
        ]
    )
    assert [r["stage"] for r in rows] == ["preprocess", "asr"]
    asr = rows[1]
    assert asr["runs"] == 2
    assert asr["failures"] == 1
    assert asr["median_s"] == 15.0
    assert asr["p95_s"] == 20.0
    assert asr["total_s"] == 30.0
    assert asr["mean_rtf"] == 20.0
    assert rows[0]["mean_rtf"] is None


def test_percentile_is_nearest_rank():
    assert tool.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 95) == 10
    assert tool.percentile([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 50) == 5


def test_render_has_header_and_one_line_per_stage():
    text = tool.render(tool.summarize([_rec("asr", 2_000, "2026-01-01T00:00:00")]))
    lines = text.splitlines()
    assert lines[0].split() == list(tool.HEADERS)
    assert lines[1].split()[0] == "asr"
    assert lines[1].split()[-1] == "-"


def test_fetch_records_follows_next_after(monkeypatch):
    import requests

    pages = [
        {"records": [_rec("asr", 1, "a")], "next_after": "u1"},
        {"records": [_rec("vad", 1, "b")], "next_after": None},
    ]
    seen: list[dict] = []

    class Resp:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            pass

        def json(self):
            return self.body

    def fake_get(url, headers, params, verify, timeout):
        seen.append(params)
        return Resp(pages[len(seen) - 1])

    monkeypatch.setattr(requests, "get", fake_get)
    out = tool.fetch_records("http://x", "t", "f", True)
    assert [r["stage"] for r in out] == ["asr", "vad"]
    assert "after" not in seen[0] and seen[1]["after"] == "u1"
