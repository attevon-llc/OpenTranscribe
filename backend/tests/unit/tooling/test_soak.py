"""``scripts/bench/soak_corpus_manifest.py`` and the ``soak-monitor`` / ``soak-report`` drivers.

The stack, the card and Docker are faked: the watch-source API and the database at the HTTP and
SQL boundaries (so the real tracking code runs), ``docker`` by an executable placed first on PATH
that logs every call. What is tested is what decides a soak's verdict: which files are chosen and
how they are linked, when the monitor stops, what it samples and from which containers, that it
uploads nothing, and which series pass or fail the criteria.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

_SCRIPTS = Path(__file__).resolve().parents[4] / "scripts" / "bench"
sys.path.insert(0, str(_SCRIPTS))
from stack_app import client
from stack_app import metrics
from stack_app import soak_db
from stack_app import soak_monitor
from stack_app import soak_report
from stack_app import soak_sample
from stack_app import soak_stats
from stack_app import watch
from stack_app.target import AppTarget

MIN = 60.0
TARGET = AppTarget("http://x", "http://u", "proj-a-engine-1", "proj-a-pg-1", "proj-a")


# --- the monitor --------------------------------------------------------------------------------

FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(json.dumps(argv) + "\n")
mine = ["proj-a-engine-1", "proj-a-pg-1"]
other = ["proj-b-engine-1", "tritonserver"]
if argv[0] == "ps":
    wanted = [a for a in argv if a.startswith("label=")][0]
    print("\n".join(mine if wanted.endswith("=proj-a") else other if wanted.endswith("=proj-b") else mine + other))
elif argv[0] == "stats":
    for name in [a for a in argv if "-" in a and not a.startswith("-") and "{{" not in a]:
        print(json.dumps({"Name": name, "MemUsage": "512MiB / 62GiB"}))
elif argv[0] == "inspect":
    for name in argv[3:]:
        print(f"/{name} 0")
"""


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "docker"
    script.write_text(FAKE_DOCKER)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))
    return log


class FakeImport:
    """A source importing 5 files: each read of the counts advances the import one step."""

    def __init__(self, total: int = 5) -> None:
        self.total, self.step, self.stuck = total, 0, False

    def stats(self) -> dict[str, int]:
        return {
            "total": self.total,
            "imported": self.total,
            "skipped": 0,
            "error": 0,
            "pending": 0,
            "waiting_for_parts": 0,
        }

    def counts(self) -> list[list[str]]:
        if not self.stuck:
            self.step += 1
        done = min(self.step, self.total)
        rows = [["completed", str(done)]] if done else []
        left = self.total - done
        if left:
            rows += (
                [["processing", "1"], ["pending", str(left - 1)]]
                if left > 1
                else [["processing", "1"]]
            )
        return rows


class _Resp:
    def __init__(self, doc: dict) -> None:
        self.doc = doc

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self.doc


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch) -> FakeImport:
    fake = FakeImport()

    def _no(*a: Any, **k: Any) -> None:
        raise AssertionError("soak-monitor must not upload or post")

    monkeypatch.setattr(watch.requests, "get", lambda url, **k: _Resp(fake.stats()))
    monkeypatch.setattr(watch.requests, "post", _no)
    monkeypatch.setattr(client, "psql", lambda target, sql, **v: fake.counts())
    monkeypatch.setattr(client, "login", lambda t: ("tok", "csrf"))
    monkeypatch.setattr(client, "upload_one", _no)
    monkeypatch.setattr(metrics, "smi", lambda gpu, query, *e: "4000")
    monkeypatch.setattr(metrics, "healthz", lambda c: {"status": "ok", "state": "ready"})

    class _NoSampler:
        def __init__(self, *a: Any) -> None:
            pass

        def start(self) -> None:
            pass

        def finish(self) -> int:
            return 4000

    monkeypatch.setattr(metrics, "Sampler", _NoSampler)
    return fake


def _monitor(
    tmp_path: Path, seconds: float, until_done: bool, target: AppTarget = TARGET
) -> dict[str, Any]:
    summary: dict[str, Any] = soak_monitor.monitor_run(
        target, tmp_path / "out", "l", "src", seconds, 1, 0.02, until_done
    )
    return summary


def _run_dir(tmp_path: Path) -> Path:
    return tmp_path / "out" / "runs" / "l"


def test_progress_is_sampled_until_the_import_ends_and_the_window_is_recorded(
    tmp_path: Path, stack: FakeImport, fake_docker: Path
) -> None:
    before = int(time.time() * 1000)
    summary = _monitor(tmp_path, 30, until_done=True)
    assert summary["progress"]["completed"] == 5 and summary["progress"]["in_flight"] == 0
    rows = soak_report.load_samples(_run_dir(tmp_path) / "samples.jsonl")
    assert len(rows) >= 5
    assert {"queued", "processing"} <= {k for r in rows for k, v in r["progress"].items() if v}
    meta = json.loads((_run_dir(tmp_path) / "monitor.json").read_text())
    assert before <= meta["start_epoch_ms"] <= meta["end_epoch_ms"]
    assert meta["source"] == "src" and meta["project"] == "proj-a"
    assert not (_run_dir(tmp_path) / "jobs.jsonl").exists()  # no per-file timing of our own


def test_the_monitor_stops_at_the_time_limit_when_the_import_never_ends(
    tmp_path: Path, stack: FakeImport, fake_docker: Path
) -> None:
    stack.stuck = True
    start = time.monotonic()
    summary = _monitor(tmp_path, 0.3, until_done=False)
    assert 0.3 <= time.monotonic() - start < 3
    assert summary["progress"]["in_flight"] == 5


def test_samples_carry_card_containers_health_and_restarts(
    tmp_path: Path, stack: FakeImport, fake_docker: Path
) -> None:
    _monitor(tmp_path, 30, until_done=True)
    last = soak_report.load_samples(_run_dir(tmp_path) / "samples.jsonl")[-1]
    assert last["vram_mib"] == 4000 and last["health_ok"] is True
    assert last["containers"] == {"proj-a-engine-1": 512.0, "proj-a-pg-1": 512.0}
    assert last["restarts"] == {"proj-a-engine-1": 0, "proj-a-pg-1": 0}


def test_only_the_target_projects_containers_are_ever_named_to_docker(
    tmp_path: Path, stack: FakeImport, fake_docker: Path
) -> None:
    _monitor(tmp_path, 30, until_done=True)
    calls = [json.loads(line) for line in fake_docker.read_text().splitlines()]
    assert {c[0] for c in calls} == {"ps", "stats", "inspect"}
    for c in calls:
        assert "proj-b" not in " ".join(c) and "tritonserver" not in " ".join(c)
        if c[0] == "ps":
            assert "label=com.docker.compose.project=proj-a" in c


def test_a_monitor_without_a_compose_project_is_refused(tmp_path: Path, stack: FakeImport) -> None:
    with pytest.raises(SystemExit, match="compose project"):
        _monitor(tmp_path, 1, False, target=AppTarget("a", "u", "e", "p"))


def test_engine_health_is_ok_only_when_ok_and_ready_and_without_error() -> None:
    assert soak_sample.health_ok({"status": "ok", "state": "ready"})
    assert not soak_sample.health_ok({"status": "degraded", "state": "ready"})
    assert not soak_sample.health_ok({"status": "ok", "state": "draining"})
    assert not soak_sample.health_ok({"error": "timeout"})
    assert not soak_sample.health_ok({})


def test_docker_memory_units_are_converted_to_mib() -> None:
    assert soak_sample.parse_mem_mib("512MiB / 62GiB") == 512.0
    assert soak_sample.parse_mem_mib("1.5GiB / 62GiB") == 1536.0
    assert soak_sample.parse_mem_mib("2048KiB / 1GiB") == 2.0
    assert soak_sample.parse_mem_mib("0B / 0B") == 0.0


# --- reading the app's timing tables ----------------------------------------------------------------


class FakeDb:
    """Timing rows in the shape of ``file_pipeline_timing``; honours the keyset cursor."""

    def __init__(self, n: int, stage_table: bool = True) -> None:
        self.stage_table = stage_table
        self.rows = [
            [
                f"t{i:03d}",
                str(i),
                str(1000 + i),
                str(2000 + i),
                "",
                "5000",
                "9000",
                "600",
                "",
                "0",
                "1500",
                f"2026-12-09 10:00:{i:02d}+00",
            ]
            for i in range(n)
        ]
        self.sql: list[str] = []
        self.vars: list[dict[str, str]] = []

    def psql(self, target, sql, **v):
        self.sql.append(sql)
        self.vars.append(v)
        if "to_regclass" in sql:
            return [["t" if self.stage_table else "f"]]
        if "FROM file_pipeline_timing" in sql:
            rest = [
                r
                for r in self.rows
                if (r[-1], r[0]) > (v["ca"], v["tid"]) or v["ca"] == "-infinity"
            ]
            return rest[: soak_db.PAGE]
        if "FROM pipeline_stage_record" in sql:
            return [[i, "asr", "engine", "success", "60000", "600"] for i in v["ids"].split(",")]
        if "GROUP BY status" in sql:
            return [["completed", str(len(self.rows))], ["error", "1"]]
        if "FROM media_file" in sql:
            return (
                [["7", "bad.mp4", "error", "decode", "corrupt header"]] if v["after"] == "0" else []
            )
        return [["3", "never.mp4", "file unreadable"]] if v["after"] == "0" else []


def test_the_window_is_read_in_keyset_pages_with_one_stage_query_per_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = FakeDb(8)
    monkeypatch.setattr(soak_db, "PAGE", 3)
    monkeypatch.setattr(client, "psql", db.psql)
    data = soak_db.fetch_window(TARGET, 1000, 9_000_000, "src")
    assert [r["task_id"] for r in data["timing"]] == [f"t{i:03d}" for i in range(8)]
    assert len(data["stages"]) == 8
    kinds = [s.split("FROM")[1].split()[0] for s in db.sql if "FROM" in s]
    assert kinds.count("file_pipeline_timing") == 3 and kinds.count("pipeline_stage_record") == 3
    # one table probe, then pages, then counts, failed files, import errors: no query per row
    assert len(db.sql) == 1 + 3 + 3 + 3
    assert not any("OFFSET" in s.upper() for s in db.sql)
    assert all(v.get("lo") in (None, "1000") for v in db.vars)
    row = data["timing"][0]
    assert row["audio_s"] == 600.0 and row["upload_ms"] == 1500.0 and row["error_ms"] is None
    assert data["media_counts"] == {"completed": 8, "error": 1}
    assert data["failures"] == [
        {"path": "bad.mp4", "status": "error", "reason": "decode corrupt header"},
        {"path": "never.mp4", "status": "import_error", "reason": "file unreadable"},
    ]


def test_an_empty_window_comes_back_empty_not_as_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    db = FakeDb(0)
    monkeypatch.setattr(client, "psql", db.psql)
    assert soak_db.fetch_window(TARGET, 0, 1, "s")["timing"] == []


def test_percentiles_interpolate_and_handle_small_inputs() -> None:
    assert soak_stats.pct([], 50) is None
    assert soak_stats.pct([7], 95) == 7
    assert soak_stats.pct([1, 2, 3, 4], 50) == 2.5
    assert soak_stats.pct(range(101), 95) == 95


# --- the report ---------------------------------------------------------------------------------

H = soak_stats.HOUR_MS


def _timing(done_ms: float, audio: float = 600.0, **kw: Any) -> dict[str, Any]:
    row = {
        "task_id": f"t{done_ms}",
        "file_id": 1,
        "created_ms": done_ms,
        "completion_ms": done_ms,
        "dispatch_ms": done_ms - 90_000,
        "perceived_ms": 50_000,
        "indexed_ms": 70_000,
        "audio_s": audio,
        "error_ms": None,
        "retries": 0,
        "upload_ms": done_ms - 100_000,
    }
    return {**row, **kw}


def _data(
    hours: float,
    per_hour: Any = lambda h: 10,
    failures: list[dict] | None = None,
    **kw: Any,
) -> dict[str, Any]:
    timing = []
    for hour in range(int(hours)):
        for j in range(per_hour(hour)):
            timing.append(_timing(hour * H + 60_000 + j * 10_000, task_id=f"t{hour}_{j}"))
    stages = [
        {
            "task_id": "a",
            "stage": "asr",
            "source": "engine",
            "outcome": "success",
            "duration_ms": 60_000.0,
            "audio_s": 600.0,
        },
        {
            "task_id": "b",
            "stage": "asr",
            "source": "engine",
            "outcome": "success",
            "duration_ms": 30_000.0,
            "audio_s": 600.0,
        },
        {
            "task_id": "c",
            "stage": "asr",
            "source": "engine",
            "outcome": "failure",
            "duration_ms": 1000.0,
            "audio_s": None,
        },
    ]
    data = {
        "window_ms": [0, int(hours * H)],
        "timing": timing,
        "stages": stages,
        "media_counts": {"completed": len(timing)},
        "failures": failures or [],
    }
    return {**data, **kw}


def _samples(
    hours: float,
    vram: Any = lambda h: 4000,
    mem: Any = lambda h: 800.0,
    healthy: Any = lambda h: True,
    restarts: Any = lambda h: 0,
) -> list[dict[str, Any]]:
    return [
        {
            "elapsed_s": i * 60.0,
            "vram_mib": vram(i / 60),
            "health_ok": healthy(i / 60),
            "containers": {"c-engine": mem(i / 60)},
            "restarts": {"c-engine": restarts(i / 60)},
        }
        for i in range(int(hours * 60) + 1)
    ]


def _verdict(
    tmp_path: Path, samples: list[dict], data: dict, explained: Path | None = None
) -> tuple[int, dict[str, str], str]:
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    (run / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in samples))
    (run / "monitor.json").write_text(json.dumps({"label": "t"}))
    code = soak_report.report(run, data, explained)
    text = (run / "report.md").read_text()
    states = {
        line.split("|")[1].strip(): line.split("|")[2].strip()
        for line in text.splitlines()
        if line.startswith("| ") and line.split("|")[2].strip() in ("pass", "fail", "insufficient")
    }
    return code, states, text


def test_a_flat_six_hour_run_passes_and_reports_per_hour_numbers_from_the_tables(
    tmp_path: Path,
) -> None:
    code, states, text = _verdict(tmp_path, _samples(6), _data(6))
    assert code == 0 and set(states.values()) == {"pass"}
    assert {"timing rows", "VRAM", "throughput", "failed jobs", "healthz ready", "restarts"} <= set(
        states
    )
    assert "| 1 | 10 | 0 | 1.67 | 100.0 / 100.0 / 100.0 | 50.0 / 50.0 | 70.0 / 70.0 |" in text
    assert "| asr (engine) | 3 | 1 | 15.0 | 19.5 |" in text  # RTF 10 and 20


def test_a_window_with_no_timing_rows_fails_loudly_never_an_empty_pass(tmp_path: Path) -> None:
    code, states, text = _verdict(tmp_path, _samples(6), _data(6, per_hour=lambda h: 0))
    assert code == 1 and states["timing rows"] == "fail"
    assert "ENABLE_BENCHMARK_TIMING" in text
    assert states["throughput"] == "fail"
    short = _verdict(tmp_path, _samples(1), _data(1, per_hour=lambda h: 0))
    assert short[0] == 1 and "ENABLE_BENCHMARK_TIMING" in short[2]


def test_timing_rows_for_few_of_the_completed_files_fail_the_coverage(tmp_path: Path) -> None:
    data = _data(6, media_counts={"completed": 200})
    code, states, _ = _verdict(tmp_path, _samples(6), data)
    assert code == 1 and states["timing coverage"] == "fail"


def test_a_fifteen_percent_vram_rise_fails_but_nine_percent_does_not(tmp_path: Path) -> None:
    code, states, _ = _verdict(
        tmp_path, _samples(6, vram=lambda h: 4000 if h < 5 else 4600), _data(6)
    )
    assert code == 1 and states["VRAM"] == "fail" and states["memory c-engine"] == "pass"
    assert _verdict(tmp_path, _samples(6, vram=lambda h: 4000 if h < 5 else 4360), _data(6))[0] == 0


def test_container_memory_rise_fails(tmp_path: Path) -> None:
    code, states, _ = _verdict(tmp_path, _samples(6, mem=lambda h: 800 + 100 * h), _data(6))
    assert code == 1 and states["memory c-engine"] == "fail"


def test_a_throughput_drop_in_the_last_hour_fails_from_database_audio(tmp_path: Path) -> None:
    code, states, text = _verdict(
        tmp_path, _samples(6), _data(6, per_hour=lambda h: 10 if h < 5 else 8)
    )
    assert code == 1 and states["throughput"] == "fail"
    assert "second hour 1.67, last hour 1.33" in text


def test_a_restart_or_one_unhealthy_sample_fails(tmp_path: Path) -> None:
    code, states, _ = _verdict(tmp_path, _samples(6, restarts=lambda h: int(h > 3)), _data(6))
    assert code == 1 and states["restarts"] == "fail"
    code, states, _ = _verdict(
        tmp_path, _samples(6, healthy=lambda h: not (2.0 < h < 2.02)), _data(6)
    )
    assert code == 1 and states["healthz ready"] == "fail"


def test_failures_fail_unless_explained_and_the_reason_is_in_the_report(tmp_path: Path) -> None:
    bad = [{"path": "00003_x.mp4", "status": "error", "reason": "decode corrupt header"}]
    code, states, text = _verdict(tmp_path, _samples(6), _data(6, failures=bad))
    assert code == 1 and states["failed jobs"] == "fail" and "corrupt header" in text
    explained = tmp_path / "e.tsv"
    explained.write_text("00003_x.mp4\ttruncated input\n")
    code, _, text = _verdict(tmp_path, _samples(6), _data(6, failures=bad), explained)
    assert code == 0 and "truncated input" in text


def test_errored_tasks_without_a_failure_row_still_fail(tmp_path: Path) -> None:
    data = _data(6)
    data["timing"][0]["error_ms"] = 123.0
    assert _verdict(tmp_path, _samples(6), data)[1]["failed jobs"] == "fail"


def test_an_errored_task_is_counted_as_failed_and_leaves_the_hour_numbers(tmp_path: Path) -> None:
    data = _data(6)
    data["timing"][0]["error_ms"] = 123.0
    data["failures"] = [{"path": "x.mp4", "status": "error", "reason": "r"}]
    _, _, text = _verdict(tmp_path, _samples(6), data)
    assert "| 1 | 9 | 1 | 1.5 |" in text


def test_a_short_run_is_insufficient_not_a_pass(tmp_path: Path) -> None:
    code, states, text = _verdict(tmp_path, _samples(1), _data(1))
    assert code == 2 and states["VRAM"] == "insufficient" and states["throughput"] == "insufficient"
    assert "not enough duration for trend" in text
    assert "## Per hour" in text  # the numbers are still reported


def test_a_short_run_that_also_failed_reports_the_failure(tmp_path: Path) -> None:
    assert _verdict(tmp_path, _samples(1, restarts=lambda h: int(h > 0.5)), _data(1))[0] == 1


def test_a_run_without_container_samples_cannot_pass(tmp_path: Path) -> None:
    samples = _samples(6)
    for r in samples:
        r["containers"], r["restarts"] = {}, {}
    code, states, _ = _verdict(tmp_path, samples, _data(6))
    assert code == 1 and states["restarts"] == "fail"


def test_the_parser_has_soak_monitor_and_soak_report() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("sar", _SCRIPTS / "stack-app-runs.py")
    assert spec is not None and spec.loader is not None
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    ap = cli.build_parser()
    got = ap.parse_args(
        ["soak-monitor", "--project", "p", "--out", "o", "--label", "l", "--source", "u"]
    )
    assert (got.sample_every, got.seconds, got.until_done) == (15, None, False)
    rep = ap.parse_args(["soak-report", "some/dir", "--fresh", "gs"])
    assert (
        rep.run_dir == Path("some/dir")
        and rep.fresh == "gs"
        and isinstance(rep, argparse.Namespace)
    )


def test_a_release_without_the_stage_table_reports_stage_rtf_as_not_measured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """v0.6.x has file_pipeline_timing but no pipeline_stage_record: no stage query, no crash."""
    db = FakeDb(4, stage_table=False)
    monkeypatch.setattr(client, "psql", db.psql)
    data = soak_db.fetch_window(TARGET, 1000, 9_000_000, "src")
    assert len(data["timing"]) == 4
    assert data["stages"] == [] and data["stage_table"] is False
    assert not any("FROM pipeline_stage_record" in s for s in db.sql)
    text = soak_report.render("v061", soak_report.evaluate([], data, {}))
    assert "Stage real-time factor: not measured" in text
