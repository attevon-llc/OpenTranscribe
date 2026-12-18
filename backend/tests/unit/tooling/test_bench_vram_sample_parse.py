"""The bench VRAM sampler parses nvidia-smi's csv line, whose temperature has decimals here.

``int("75.94")`` raised on every sample in the v0.7.0 baseline-3 run, so the sampler logged a
warning per sample, kept none, and the report recorded a VRAM peak of 0.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"


@pytest.fixture
def monitors(monkeypatch):
    monkeypatch.syspath_prepend(str(_SCRIPTS))
    for name in list(sys.modules):
        if name.split(".")[0] == "bench_parallel":
            monkeypatch.delitem(sys.modules, name)
    return importlib.import_module("bench_parallel.monitors")


def test_a_decimal_temperature_is_parsed(monitors):
    sample = monitors.parse_vram_line("10240, 12288, 2048, 97, 75.94\n", 1.5)
    assert (sample.used_mb, sample.total_mb, sample.free_mb, sample.utilization_pct) == (
        10240,
        12288,
        2048,
        97,
    )
    assert sample.temp_c == pytest.approx(75.94)
    assert sample.timestamp == 1.5


def test_a_whole_temperature_is_still_parsed(monitors):
    assert monitors.parse_vram_line("1, 2, 1, 0, 41", 0.0).temp_c == 41.0


def test_the_sampler_keeps_a_sample_with_a_decimal_temperature(monitors, monkeypatch):
    class _Done:
        returncode = 0
        stdout = "512, 12288, 11776, 3, 61.5\n"

    monkeypatch.setattr(monitors.subprocess, "run", lambda *_a, **_k: _Done())
    sample = monitors.VramMonitor(gpu_id=1)._sample()
    assert sample is not None
    assert sample.used_mb == 512
