"""``scripts/bench/bench_parallel/fairness.py``: the short file's speed in a mix over its solo speed."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "bench" / "bench_parallel" / "fairness.py"
_GATE = _REPO / "scripts" / "bench" / "parity_gate.py"
_THRESHOLDS = _REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"

_spec = importlib.util.spec_from_file_location("bench_fairness", _SCRIPT)
assert _spec and _spec.loader
fair = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fair)

_ID = {"commit": "abc", "gpu": {"index": 1, "name": "RTX A6000", "pci_bus_id": "00000000:81:00.0"}}


def _rec(name: str, duration: float, wall: float, batch: int, status: str = "completed") -> dict:
    return {
        "filename": name,
        "duration_s": duration,
        "wall_elapsed_s": wall,
        "batch_size": batch,
        "status": status,
    }


def _run(files: list[dict], **extra) -> dict:
    return {"identity": copy.deepcopy(_ID), "asr_provenance": "yes", "files": files, **extra}


def _mix(short_wall: float) -> dict:
    files = [_rec("short.mp4", 300.0, short_wall, 8)]
    files += [_rec(f"long{i}.wav", 3600.0, 900.0, 8) for i in range(7)]
    return _run(files)


def _solo(wall: float = 3.0) -> dict:
    return _run([_rec("short.mp4", 300.0, wall, 1)])


def test_the_ratio_is_mixed_speed_over_solo_speed_of_the_shortest_file():
    got = fair.fairness(_solo(3.0), _mix(7.5), 8)

    assert got["filename"] == "short.mp4"
    assert got["solo_rtf"] == pytest.approx(100.0)  # 300 s of audio in 3 s
    assert got["mix_rtf"] == pytest.approx(40.0)  # 300 s of audio in 7.5 s
    assert got["ratio"] == pytest.approx(0.4)


def test_a_starved_short_file_fails_the_committed_gate(tmp_path):
    out = tmp_path / "fairness.json"
    solo, mix = tmp_path / "solo.json", tmp_path / "mix.json"
    solo.write_text(json.dumps(_solo(3.0)))
    mix.write_text(json.dumps(_mix(23.0)))  # 300 / 23 = 13x: v0.7.0's measured collapse
    done = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "--solo",
            str(solo),
            "--mix",
            str(mix),
            "--system",
            "t",
            "--out",
            str(out),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr

    gate = subprocess.run(
        [
            sys.executable,
            str(_GATE),
            "--scores",
            str(out),
            "--thresholds",
            str(_THRESHOLDS),
            "--family",
            "fairness",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert gate.returncode == 1, gate.stdout + gate.stderr
    assert "FAIL" in gate.stdout

    mix.write_text(json.dumps(_mix(7.0)))  # 300 / 7 = 43x of 100x: 43%
    assert (
        subprocess.run(
            [
                sys.executable,
                str(_SCRIPT),
                "--solo",
                str(solo),
                "--mix",
                str(mix),
                "--system",
                "t",
                "--out",
                str(out),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        ).returncode
        == 0
    )
    ok = subprocess.run(
        [
            sys.executable,
            str(_GATE),
            "--scores",
            str(out),
            "--thresholds",
            str(_THRESHOLDS),
            "--family",
            "fairness",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ok.returncode == 0, ok.stdout + ok.stderr


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda solo, mix: mix["identity"].update(commit="other"), "another commit or card"),
        (lambda solo, mix: solo["identity"].update(gpu=None), "no commit and GPU identity"),
        (lambda solo, mix: mix.update(asr_provenance="fallback"), "not served by the requested"),
        (lambda solo, mix: mix["files"].pop(), "need that many"),
        (lambda solo, mix: mix["files"][0].update(status="error"), "'error'"),
        (lambda solo, mix: solo["files"].clear(), "once in the mix and once solo"),
    ],
)
def test_incomparable_runs_are_refused_not_scored(mutate, message):
    solo, mix = _solo(), _mix(7.5)
    mutate(solo, mix)
    with pytest.raises(fair.FairnessError, match=message):
        fair.fairness(solo, mix, 8)
