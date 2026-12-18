"""fidelity_ab.py fails a fast dataset whose endpoint latency or store load drifts from the real one."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path

TOOL = Path(__file__).resolve().parents[3] / "scripts" / "bench/perf/load/tools/fidelity_ab.py"
spec = importlib.util.spec_from_file_location("fidelity_ab_under_test", TOOL)
assert spec is not None and spec.loader is not None
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def _run(path: Path, p50: int, p95: int, pool: float, count: int = 100) -> Path:
    path.mkdir()
    with (path / "locust_stats.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["Type", "Name", "Request Count", "50%", "95%"])
        w.writerow(["GET", "/api/files", count, p50, p95])
        w.writerow(["", "Aggregated", count, p50, p95])
    with (path / "samples.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ts", "source", "name", "value"])
        for ts in range(3):
            w.writerow([ts, "pool", "db_pool_checked_out", pool])
            w.writerow([ts, "host", "loadavg_1", 99])
    return path


def test_within_tolerance_passes(tmp_path):
    real = _run(tmp_path / "real", 100, 200, 10)
    fast = _run(tmp_path / "fast", 110, 220, 11)
    assert tool.compare(real, fast, 0.15, 0.20, 20) == []
    assert tool.main([str(real), str(fast)]) == 0


def test_latency_drift_fails(tmp_path):
    real = _run(tmp_path / "real", 100, 200, 10)
    fast = _run(tmp_path / "fast", 100, 300, 10)
    problems = tool.compare(real, fast, 0.15, 0.20, 20)
    assert len(problems) == 1 and "95%" in problems[0]
    assert tool.main([str(real), str(fast)]) == 1


def test_store_drift_fails_and_host_rows_are_ignored(tmp_path):
    real = _run(tmp_path / "real", 100, 200, 10)
    fast = _run(tmp_path / "fast", 100, 200, 20)
    problems = tool.compare(real, fast, 0.15, 0.20, 20)
    assert len(problems) == 1 and problems[0].startswith("pool:db_pool_checked_out")


def test_small_samples_are_skipped(tmp_path):
    real = _run(tmp_path / "real", 100, 200, 10, count=5)
    fast = _run(tmp_path / "fast", 900, 900, 10, count=5)
    assert tool.compare(real, fast, 0.15, 0.20, 20) == []


def test_missing_run_dir_exits_2(tmp_path):
    assert tool.main([str(tmp_path / "a"), str(tmp_path / "b")]) == 2
