"""``scripts/engine/engine_probe_rss.py``: anonymous memory per job from a (fake) ``/proc``."""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "engine_probe_rss", _REPO / "scripts" / "engine" / "engine_probe_rss.py"
)
assert _spec and _spec.loader
rss = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rss)

_ENGINE = 100


def _proc(root: Path, pid: int, ppid: int, anon_kb: int, rss_kb: int) -> None:
    (root / str(pid)).mkdir(exist_ok=True)
    (root / str(pid) / "status").write_text(
        f"Name:\tx\nPPid:\t{ppid}\nVmRSS:\t{rss_kb} kB\nRssAnon:\t{anon_kb} kB\nRssFile:\t1 kB\n"
    )


def _drop(root: Path, pid: int) -> None:
    (root / str(pid) / "status").unlink()
    (root / str(pid)).rmdir()


def _args(**kw) -> argparse.Namespace:
    base = {"container": "c", "duration": 6.0, "interval": 1.0, "inflight": 1}
    return argparse.Namespace(**{**base, **kw})


def _measure(tmp_path: Path, plan: Sequence[tuple[int, int | None]], inflight: int = 1):
    """Run the sampler over a fake /proc that steps through ``(engine anon kB, child kB)``."""
    ticks = iter(plan)

    def tick(*_ignored: float) -> None:
        anon, child = next(ticks, plan[-1])
        # An engine with 1 GB of file-backed pages: VmRSS must never be what is measured.
        _proc(tmp_path, _ENGINE, 1, anon, anon + 1_000_000)
        if child is None and (tmp_path / "200").exists():
            _drop(tmp_path, 200)
        elif child is not None:
            _proc(tmp_path, 200, _ENGINE, 0, child)

    tick()  # the state the first sample sees; every sleep then advances one step
    return rss.run(
        _args(duration=float(len(plan)), inflight=inflight),
        proc_root=tmp_path,
        sleep=tick,
        pid=_ENGINE,
    )


def test_per_job_memory_is_anon_above_baseline_plus_the_childs_rss(tmp_path):
    mb = 1024
    plan = [(500 * mb, None)] * 2 + [(600 * mb, 80 * mb), (650 * mb, 120 * mb), (560 * mb, None)]
    got, n = _measure(tmp_path, plan)

    assert n == 5
    assert got["baseline_anon_mb"] == 500.0
    assert got["engine_anon_peak_mb"] == 650.0
    assert got["child_rss_peak_mb"] == 120.0
    # Worst sample: (650 - 500) + 120. The file-backed 1 GB of VmRSS is not counted.
    assert got["per_job_mb"] == 270.0


def test_the_figure_divides_by_the_jobs_in_flight(tmp_path):
    mb = 1024
    plan = [(500 * mb, None)] * 2 + [(800 * mb, 100 * mb)] * 2
    got, _ = _measure(tmp_path, plan, inflight=2)

    assert got["per_job_mb"] == 200.0  # (300 + 100) / 2


def test_a_job_that_leaks_with_duration_fails_the_committed_gate(tmp_path):
    mb = 1024
    plan = [(500 * mb, None)] * 2 + [(500 * mb + i * 40 * mb, 50 * mb) for i in range(1, 10)]
    got, n = _measure(tmp_path, plan)
    assert got["per_job_mb"] == 410.0  # 360 grown + 50 child

    out = tmp_path / "rss.json"
    out.write_text(
        json.dumps(
            {
                "schema": "ot-parity-score/v1",
                "aggregate": {"per_job_mb": {"value": got["per_job_mb"], "n": n}},
            }
        )
    )
    gate = subprocess.run(
        [
            sys.executable,
            str(_REPO / "scripts" / "bench" / "parity_gate.py"),
            "--scores",
            str(out),
            "--thresholds",
            str(_REPO / "docs" / "results" / "benchmark-corpus" / "parity_thresholds.json"),
            "--family",
            "rss",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert gate.returncode == 1, gate.stdout + gate.stderr


def test_no_job_while_sampling_is_an_error_not_a_zero(tmp_path):
    with pytest.raises(rss.RssProbeError, match="no decoder child"):
        _measure(tmp_path, [(500 * 1024, None)] * 4)


def test_starting_the_sampler_after_the_job_is_an_error(tmp_path):
    with pytest.raises(rss.RssProbeError, match="no idle sample"):
        _measure(tmp_path, [(600 * 1024, 80 * 1024)] * 3)


def test_the_engine_disappearing_is_an_error(tmp_path):
    _proc(tmp_path, _ENGINE, 1, 1, 1)
    _drop(tmp_path, _ENGINE)
    with pytest.raises(rss.RssProbeError, match="is gone"):
        rss.sample(tmp_path, _ENGINE)


def test_descendants_follow_the_whole_parent_chain(tmp_path):
    _proc(tmp_path, _ENGINE, 1, 1, 1)
    _proc(tmp_path, 200, _ENGINE, 0, 10)
    _proc(tmp_path, 300, 200, 0, 20)  # a grandchild
    _proc(tmp_path, 400, 1, 0, 30)  # unrelated
    assert sorted(rss.descendants(tmp_path, _ENGINE)) == [200, 300]
