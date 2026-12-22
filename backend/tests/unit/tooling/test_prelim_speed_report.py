"""``scripts/bench/prelim_speed_report.py``: one benchmark run becomes a report and a ledger row.

Hand-computed expectations: 3600 s of audio in a 36 s solo pass is 100 times real time.
"""

from __future__ import annotations

import importlib.util
import wave
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "bench" / "prelim_speed_report.py"
_spec = importlib.util.spec_from_file_location("prelim_speed_report", _SCRIPT)
assert _spec is not None and _spec.loader is not None
report = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(report)

_META = {
    "date": "2026-12-22",
    "label": "t",
    "commit": "abc1234",
    "load_start": "10.0",
    "load_end": "12.0",
}


def _run_json(failed: dict | None = None) -> dict:
    return {
        "peak_vram_mib": 7000,
        "modes": {
            "solo": {
                "walls_s": {"a": 10.0, "b": 26.0},
                "total_wall_s": 36.0,
                "failed": failed or {},
            },
            "concurrent": {"walls_s": {"a": 20.0, "b": 24.0}, "total_wall_s": 24.0, "failed": {}},
        },
    }


def test_times_real_time_is_audio_over_wall() -> None:
    s = report.summarise(_run_json(), {"a": 1000.0, "b": 2600.0})
    assert s["solo"]["xrt"] == pytest.approx(100.0)
    assert s["concurrent"]["xrt"] == pytest.approx(150.0)
    assert s["audio_s"] == pytest.approx(3600.0)


def test_ledger_row_matches_header_columns_and_carries_commit() -> None:
    s = report.summarise(_run_json(), {"a": 1000.0, "b": 2600.0})
    row = report.ledger_row(s, _META, 2).rstrip("\n").split("\t")
    assert len(row) == len(report.LEDGER_HEADER.rstrip("\n").split("\t"))
    assert row[2] == "abc1234" and row[6] == "100" and row[9] == "7000"


def test_report_lists_every_file_and_a_failed_pass_is_counted() -> None:
    s = report.summarise(_run_json({"a": "boom"}), {"a": 1000.0, "b": 2600.0})
    text = report.render(s, {"a": 1000.0, "b": 2600.0}, _META)
    assert "| a | 1000 | 10.00 | 100 |" in text and "| solo | 36.0 | 100 | 1 |" in text


def test_audio_seconds_reads_the_wav_header(tmp_path: Path) -> None:
    p = tmp_path / "x.wav"
    with wave.open(str(p), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 32000)
    assert report.audio_seconds(p) == pytest.approx(2.0)


def test_floor_passes_at_or_above_and_names_the_regression_below() -> None:
    s = report.summarise(_run_json(), {"a": 1000.0, "b": 2600.0})  # solo 100 times real time
    assert report.floor_message(s, 100.0) is None
    assert report.floor_message(s, 0.0) is None
    below = report.floor_message(s, 150.0)
    assert below is not None and "100" in below and "150" in below


def test_floor_treats_a_failed_solo_pass_as_below_any_floor() -> None:
    s = report.summarise(_run_json({"a": "boom"}), {"a": 1000.0, "b": 2600.0})
    assert "failed files" in (report.floor_message(s, 1.0) or "")
