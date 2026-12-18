"""The engine concurrency probe and its summary (engine_concurrency_probe.py, engine_probe_summary.py).

The probe's cells are differences of two ``/metrics`` scrapes, and the summary hands each speakrs
timing line to the cell whose file it measured: a line given to the wrong cell would put one
recording's clustering time in another's row.
"""

from __future__ import annotations

import sys
from pathlib import Path

_DIR = Path(__file__).resolve().parents[4] / "scripts" / "bench" / "wn_oracle"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import engine_concurrency_probe as probe
import engine_probe_summary as summary

_METRICS = """\
# TYPE ot_engine_stage_seconds histogram
ot_engine_stage_seconds_sum{stage="asr"} 12.5
ot_engine_stage_seconds_count{stage="asr"} 3
ot_engine_stage_seconds_bucket{stage="asr",le="1.0"} 3
ot_engine_model_request_total{model="speakrs-community1",outcome="success"} 4
ot_engine_vram_lease_error_bytes{model="speakrs-community1"} -1945108480
ot_engine_unrelated_total 9
"""


def test_parse_keeps_only_the_series_it_names() -> None:
    sums = probe.parse(_METRICS, probe._DELTA)
    assert sums == {
        'ot_engine_stage_seconds_sum{stage="asr"}': 12.5,
        'ot_engine_stage_seconds_count{stage="asr"}': 3.0,
        'ot_engine_model_request_total{model="speakrs-community1",outcome="success"}': 4.0,
    }
    gauges = probe.parse(_METRICS, probe._GAUGE)
    assert gauges == {'ot_engine_vram_lease_error_bytes{model="speakrs-community1"}': -1945108480.0}


def test_deltas_drop_series_that_did_not_move_and_count_new_ones_from_zero() -> None:
    before = {'a{x="1"}': 2.0, 'b{x="1"}': 5.0}
    after = {'a{x="1"}': 5.0, 'b{x="1"}': 5.0, 'c{x="1"}': 1.5}
    assert probe.deltas(before, after) == {'a{x="1"}': 3.0, 'c{x="1"}': 1.5}


def _event(message: str, **fields: float | int | str) -> dict[str, float | int | str]:
    return {"message": message, **fields}


def test_split_cells_gives_each_cell_the_lines_of_its_own_files() -> None:
    warmup = [
        _event("Multi-mask embedding timing", embed_ms=0),
        _event("Concurrent seg+emb complete", inference_ms="4"),
    ]

    def one_file(tag: int) -> list[dict[str, float | int | str]]:
        return [
            _event("Multi-mask embedding timing", embed_ms=tag),
            _event("Concurrent seg+emb complete", inference_ms=str(tag)),
            _event("VBx total timing", vbx_total_us=str(tag * 1000)),
        ]

    events = [*warmup, *one_file(10), *one_file(20), *one_file(30)]
    cells = summary.split_cells(events, [1, 2])
    assert [summary.sub_stages(c).get("embed_ms") for c in cells] == [10.0, 50.0]
    assert [summary.sub_stages(c).get("vbx_ms") for c in cells] == [10.0, 50.0]


def test_sub_stages_convert_microsecond_fields_to_milliseconds() -> None:
    stages = summary.sub_stages(
        [_event("AHC total timing", ahc_us="486605"), _event("PLDA timing", plda_us="330945")]
    )
    assert stages == {"ahc_ms": 486.6, "plda_ms": 330.9}
