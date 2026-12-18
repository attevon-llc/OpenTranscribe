"""The load test's stack sampler and its run summary (``scripts/bench/perf/load/``).

The sampler's parsers are fed the exact text each tool prints; its guards (a ``--fresh`` stack
only, never GPU 0) are checked to refuse. The summary is run on a synthetic run directory and
must fail it when a limit in ``thresholds.toml`` is broken.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
import tomllib
from pathlib import Path

import pytest

from app.core.queues import CeleryQueues
from tests.fixtures.locust_stub import LOAD_DIR


def _module(monkeypatch, name: str):
    monkeypatch.syspath_prepend(str(LOAD_DIR))
    for dep in ("scenario", name):
        spec = importlib.util.spec_from_file_location(dep, LOAD_DIR / f"{dep}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, dep, module)
        spec.loader.exec_module(module)
    return sys.modules[name]


@pytest.fixture
def sampler(monkeypatch):
    return _module(monkeypatch, "sampler")


@pytest.fixture
def summarize(monkeypatch):
    return _module(monkeypatch, "summarize")


# --- sampler ---------------------------------------------------------------------------------


def test_the_sampler_reads_every_celery_queue(sampler):
    assert tuple(CeleryQueues.ALL) == sampler.QUEUES


@pytest.mark.parametrize("raw", ["0", "0,1", "1,0,2", ""])
def test_gpu_0_and_an_empty_list_are_refused(sampler, raw):
    with pytest.raises(ValueError):
        sampler.parse_gpus(raw)


def test_the_project_gpus_are_accepted(sampler, monkeypatch):
    monkeypatch.delenv("OT_FORBIDDEN_GPUS", raising=False)
    assert sampler.parse_gpus("1,2") == (1, 2)


def test_the_forbidden_list_comes_from_the_environment(sampler, monkeypatch):
    monkeypatch.setenv("OT_FORBIDDEN_GPUS", "2")
    assert sampler.parse_gpus("0,1") == (0, 1)
    with pytest.raises(ValueError):
        sampler.parse_gpus("1,2")


def test_the_sampler_refuses_a_stack_that_is_not_fresh(sampler, capsys):
    assert sampler.main(["--out", "/nonexistent-run-dir"]) == 2
    assert "--fresh NAME is required" in capsys.readouterr().err


def test_only_the_requested_gpus_are_recorded(sampler):
    text = "0, 40000, 49140, 99\n1, 3000, 12288, 45\n2, 100, 49140, 0\n"

    rows = sampler.parse_nvidia(text, (1,))

    assert rows == [
        ("gpu", "gpu1:mem_used_mib", 3000.0),
        ("gpu", "gpu1:mem_total_mib", 12288.0),
        ("gpu", "gpu1:util_pct", 45.0),
    ]


def test_pg_states_and_long_idle_transactions_are_counted(sampler):
    text = "active,3,0,0.5\nidle,20,0,0\nidle in transaction,2,1,12.5\n"

    rows = {(s, n): v for s, n, v in sampler.parse_pg(text)}

    assert rows[("pg", "state:active")] == 3
    assert rows[("pg", "state:idle in transaction")] == 2
    assert rows[("pg", "idle_in_transaction_over_1s")] == 1
    assert rows[("pg", "oldest_xact_s")] == 12.5


def test_the_cumulative_deadlock_counter_is_its_own_series_not_a_connection_state(sampler):
    text = "active,3,0,0.5\n__deadlocks,12,0,0\n"

    rows = sampler.parse_pg(text)

    assert ("pg", "deadlocks_total", 12.0) in rows
    assert not any(name == "state:__deadlocks" for _, name, _ in rows)
    assert "pg_stat_database" in sampler.PG_SQL


def test_knn_stats_sum_counters_and_keep_the_largest_gauge_over_the_nodes(sampler):
    text = json.dumps(
        {
            "circuit_breaker_triggered": False,
            "nodes": {
                "a": {"graph_memory_usage": 100, "hit_count": 5, "miss_count": 1, "unknown": 9},
                "b": {"graph_memory_usage": 300, "hit_count": 7, "knn_query_requests": 4},
            },
        }
    )

    rows = {(n): v for _s, n, v in sampler.parse_knn(text)}

    assert rows == {
        "circuit_breaker_triggered": 0.0,
        "graph_memory_usage": 300.0,
        "hit_count": 12.0,
        "miss_count": 1.0,
        "knn_query_requests": 4.0,
    }


def test_a_tripped_knn_circuit_breaker_is_recorded(sampler):
    rows = sampler.parse_knn(json.dumps({"circuit_breaker_triggered": True, "nodes": {}}))

    assert rows == [("knn", "circuit_breaker_triggered", 1.0)]


def test_pool_gauges_are_read_from_the_metrics_text(sampler):
    text = (
        "# HELP db_pool_capacity x\n# TYPE db_pool_capacity gauge\n"
        "db_pool_capacity 30.0\ndb_pool_checked_out 7.0\n"
        'http_requests_in_flight{handler="all"} 4.0\nother_metric 1\n'
    )

    rows = sampler.parse_metrics(text)

    assert rows == [
        ("pool", "db_pool_capacity", 30.0),
        ("pool", "db_pool_checked_out", 7.0),
        ("pool", 'http_requests_in_flight{handler="all"}', 4.0),
    ]


def test_queue_depths_pair_with_the_queue_names(sampler):
    text = "\n".join(str(i) for i in range(len(sampler.QUEUES))) + "\n"

    rows = sampler.parse_queues(text)

    assert rows[0] == ("queue", "gpu", 0.0)
    assert rows[-1] == ("queue", "celery", float(len(sampler.QUEUES) - 1))
    with pytest.raises(ValueError):
        sampler.parse_queues("1\n2\n")


def test_container_stats_are_named_by_compose_service(sampler):
    text = (
        '{"ID":"abc123def456","Name":"otfresh-p-backend-1","CPUPerc":"150.25%",'
        '"MemUsage":"1.5GiB / 31GiB"}\n'
    )

    rows = sampler.parse_docker_stats(text, {"abc123def456": "backend"})

    assert rows == [
        ("container", "cpu_pct:backend", 150.25),
        ("container", "mem_bytes:backend", 1.5 * 1024**3),
    ]


# --- summary ---------------------------------------------------------------------------------

_STATS_HEADER = ["Type", "Name", "Request Count", "Failure Count", "50%", "95%", "99%"]


def _write(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _run_dir(
    tmp_path: Path,
    *,
    read_p95: int,
    failures: int,
    idle_txn: int = 0,
    sweeps: int = 2,
    pool_sweeps: int | None = None,
    api_connections: int = 5,
    deadlocks: int = 0,
    canary_hits: int | None = 0,
    keyword_p95: int = 700,
    login_p95: int = 700,
    profile: str = "leak",
) -> Path:
    """``sweeps`` sampler sweeps; only the first ``pool_sweeps`` got an API answer (default all)."""
    pool_sweeps = sweeps if pool_sweeps is None else pool_sweeps
    samples: list[list[object]] = []
    for i in range(sweeps):
        ts = 1.0 + 5 * i
        samples += [
            [ts, "pg", "idle_in_transaction_over_1s", idle_txn if i == 1 else 0],
            [ts, "pg", "deadlocks_total", 7 + (deadlocks if i == sweeps - 1 else 0)],
            [ts, "pgapi", "connections", api_connections],
            [ts, "pgapi", "capacity", 60],
            [ts, "container", "mem_bytes:backend", 1000 + 100 * (i == sweeps - 1)],
        ]
        if i < pool_sweeps:
            samples += [
                [ts, "pool", "db_pool_capacity", 30],
                [ts, "pool", "db_pool_checked_out", 5],
            ]
    _write(
        tmp_path / "locust_stats.csv",
        _STATS_HEADER,
        [
            ["GET", "files.list", 1000, failures, 80, read_p95, read_p95 + 100],
            ["POST", "comments.create", 100, 0, 50, 300, 600],
            ["POST", "login", 100, 0, 400, login_p95, login_p95 + 200],
            ["SSE", "mock-gpt first token", 50, 0, 900, 1500, 2000],
            ["WS", "echo round trip", 500, 0, 5, 40, 90],
            ["GET", "search keyword", 100, 0, 100, keyword_p95, keyword_p95 + 100],
            ["GET", "search hybrid", 100, 0, 200, 1400, 1600],
            ["GET", "rarely called", 3, 0, 9000, 9000, 9000],
            *(
                [["GET", "files.detail cross-tenant canary", 40, canary_hits, 20, 60, 90]]
                if canary_hits is not None
                else []
            ),
            ["", "Aggregated", 1653, failures, 80, 400, 900],
        ],
    )
    _write(
        tmp_path / "locust_failures.csv",
        ["Method", "Name", "Error", "Occurrences"],
        [["GET", "files.list", "HTTP 500", failures]] if failures else [],
    )
    _write(tmp_path / "samples.csv", ["ts", "source", "name", "value"], samples)
    (tmp_path / "env.txt").write_text(f"profile:  {profile}   mix: mixed\n")
    return tmp_path


def _limits() -> dict:
    return tomllib.loads((LOAD_DIR / "thresholds.toml").read_text())


def test_a_run_inside_every_limit_passes(summarize, tmp_path):
    report, verdict = summarize.summarize(_run_dir(tmp_path, read_p95=200, failures=0), _limits())

    assert verdict.failures == []
    assert "**Verdict: PASS**" in report
    assert "| too few |" in report  # the 3-request row is shown but not judged


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"read_p95": 1500, "failures": 0}, "GET files.list: p95 1500.0"),
        ({"read_p95": 400, "failures": 50}, "error rate"),
        ({"read_p95": 200, "failures": 0, "idle_txn": 2}, "idle in a transaction"),
        # SLOs of issue #1174: each is the only thing wrong with its run.
        ({"read_p95": 350, "failures": 0}, "GET files.list: p95 350.0"),
        ({"read_p95": 200, "failures": 0, "keyword_p95": 900}, "GET search keyword: p95 900"),
        ({"read_p95": 200, "failures": 0, "login_p95": 900}, "POST login: p95 900"),
        ({"read_p95": 200, "failures": 0, "deadlocks": 1}, "1 deadlocks during the run"),
        ({"read_p95": 200, "failures": 0, "canary_hits": 1}, "1 cross-tenant canary requests"),
        ({"read_p95": 200, "failures": 0, "canary_hits": None}, "canary ran 0 probes"),
    ],
)
def test_a_broken_limit_fails_the_run(summarize, tmp_path, kwargs, reason):
    report, verdict = summarize.summarize(_run_dir(tmp_path, **kwargs), _limits())

    assert "**Verdict: FAIL**" in report
    assert any(reason in failure for failure in verdict.failures), verdict.failures


def test_the_command_writes_the_report_and_exits_1_on_a_failed_run(summarize, tmp_path):
    run_dir = _run_dir(tmp_path, read_p95=5000, failures=0)

    assert summarize.main([str(run_dir)]) == 1
    assert (run_dir / "summary.md").read_text().startswith("# Load test:")


def test_a_run_without_locust_output_is_unusable(summarize, tmp_path):
    assert summarize.main([str(tmp_path)]) == 2


# --- T7: a run that sampled almost nothing, or whose pool was full, cannot pass --------------


def test_a_saturated_pool_fails_the_run_even_when_the_api_stopped_answering_metrics(
    summarize, tmp_path
):
    # M2 run 05: 2 of 111 /metrics samples arrived, both unsaturated, and the report said
    # "0.0% saturated". Postgres is asked directly, so every sweep has the API's connections.
    run_dir = _run_dir(
        tmp_path, read_p95=200, failures=0, sweeps=111, pool_sweeps=2, api_connections=60
    )

    report, verdict = summarize.summarize(run_dir, _limits())

    assert "**Verdict: FAIL**" in report
    assert any("held its whole DB pool" in f for f in verdict.failures), verdict.failures


def test_a_run_whose_pg_stat_activity_samples_are_mostly_missing_fails(summarize, tmp_path):
    run_dir = _run_dir(tmp_path, read_p95=200, failures=0, sweeps=10)
    rows: list[list[object]] = [list(r) for r in csv.reader((run_dir / "samples.csv").open())]
    kept = [r for r in rows[1:] if r[1] != "pgapi" or r[0] in ("1.0", "6.0")]
    _write(run_dir / "samples.csv", [str(h) for h in rows[0]], kept)

    _report, verdict = summarize.summarize(run_dir, _limits())

    assert any("coverage for 'pgapi' is 20%" in f for f in verdict.failures), verdict.failures


def test_a_full_set_of_unsaturated_samples_passes_the_coverage_rule(summarize, tmp_path):
    run_dir = _run_dir(tmp_path, read_p95=200, failures=0, sweeps=20, pool_sweeps=4)

    _report, verdict = summarize.summarize(run_dir, _limits())

    assert verdict.failures == []


def test_the_api_connection_query_names_the_container_and_the_app_name(sampler):
    sql = sampler.API_CONN_SQL.format(app=sampler.API_APP_NAME, ips="172.18.0.5")

    assert "application_name = 'opentranscribe-api'" in sql
    assert "'172.18.0.5'" in sql
    assert sampler.parse_api_connections("37\n", 60) == [
        ("pgapi", "connections", 37.0),
        ("pgapi", "capacity", 60.0),
    ]
    assert sampler.parse_ips("172.18.0.5 \n") == ["172.18.0.5"]
    assert sampler.parse_ips("x'; DROP") == []  # nothing but an address reaches the SQL


@pytest.mark.parametrize(
    ("env", "want"),
    [("20 40", 61.0), ("5 0", 6.0), (" ", 61.0), ("15 15 2", 62.0), ("20 40 2", 122.0)],
)
def test_the_pool_capacity_comes_from_the_containers_env(sampler, env, want):
    assert sampler.parse_pool_capacity(env) == want


def test_a_hybrid_search_is_judged_by_the_hybrid_limit_not_the_keyword_one(summarize, tmp_path):
    # 1,400 ms is over the keyword limit (800) and inside the hybrid one (1,500): the same
    # number passes or fails by the mode in the row's name.
    run_dir = _run_dir(tmp_path, read_p95=200, failures=0)

    _report, verdict = summarize.summarize(run_dir, _limits())

    assert verdict.failures == []
    assert summarize.limits_for("read", "search hybrid", _limits()) == {"p95_ms": 1500}
    assert summarize.limits_for("read", "search", _limits()) == {"p95_ms": 1500}
    assert summarize.limits_for("read", "search keyword", _limits()) == {"p95_ms": 800}


def test_a_profile_without_the_canary_persona_is_not_failed_for_lacking_it(summarize, tmp_path):
    run_dir = _run_dir(tmp_path, read_p95=200, failures=0, canary_hits=None, profile="hot-file")

    _report, verdict = summarize.summarize(run_dir, _limits())

    assert verdict.failures == []


def test_the_slo_values_are_the_ones_the_issue_states():
    limits = _limits()

    assert limits["read"]["p95_ms"] == 300
    assert limits["write"]["p95_ms"] == 500
    # Login is judged on its own: the FIPS hash alone is 610-710 ms p95, so 800 ms (not the write 500 ms).
    assert limits["login"]["p95_ms"] == 800
    assert limits["overall"]["max_error_rate"] == 0.001
    assert (limits["search"]["keyword_p95_ms"], limits["search"]["hybrid_p95_ms"]) == (800, 1500)
    assert limits["stream"]["first_token_p95_ms"] == 5000
    assert limits["deadlock"]["max_deadlocks"] == 0
    assert limits["cross_tenant"]["max_hits"] == 0


def test_a_run_without_samples_csv_fails_instead_of_passing_vacuously(summarize, tmp_path):
    run_dir = _run_dir(tmp_path, read_p95=200, failures=0)
    (run_dir / "samples.csv").unlink()

    _report, verdict = summarize.summarize(run_dir, _limits())

    assert any("samples.csv missing" in f for f in verdict.failures), verdict.failures


# --- pool capacity, holders, host pressure, memory slope, mock-slow -----------------------------


def test_two_workers_each_own_a_pool_so_capacity_is_per_worker(sampler):
    assert sampler.parse_pool_capacity("15 15 2") == 62.0


def test_only_checked_out_connections_are_counted_against_capacity(sampler):
    sql = sampler.API_CONN_SQL.format(app=sampler.API_APP_NAME, ips="172.18.0.5")

    assert "state IS DISTINCT FROM 'idle'" in sql


def test_thirty_connections_of_two_workers_are_not_saturated(summarize, tmp_path):
    run_dir = _run_dir(tmp_path, read_p95=200, failures=0, api_connections=30)
    rows = [[1.0 + 5 * i, "pgapi", "capacity", 62] for i in range(2)]
    samples: list[list[object]] = [
        list(r) for r in _read_rows(run_dir / "samples.csv") if r[2] != "capacity"
    ]
    _write(run_dir / "samples.csv", ["ts", "source", "name", "value"], samples + rows)

    report, verdict = summarize.summarize(run_dir, _limits())

    assert verdict.failures == []
    assert "0.0% of 2 samples had the API at pool capacity" in report


def _read_rows(path: Path) -> list[list[str]]:
    with path.open(newline="") as fh:
        return [row for i, row in enumerate(csv.reader(fh)) if i]


def test_holders_are_parsed_with_pid_query_and_blockers(sampler):
    text = '4242,opentranscribe-api,172.18.0.5,idle in transaction,Client:ClientRead,3.5,,"SELECT 1, 2"\n'

    [row] = sampler.parse_holders(text)

    assert row["pid"] == "4242"
    assert row["xact_age_s"] == "3.5"
    assert row["query"] == "SELECT 1, 2"
    assert "pg_blocking_pids" in sampler.HOLDERS_SQL
    assert "xact_start" in sampler.HOLDERS_SQL


def test_host_pressure_and_load_become_rows(sampler):
    psi = "some avg10=1.50 avg60=0.5 avg300=0.1 total=900\nfull avg10=0.25 avg60=0 avg300=0 total=70\n"

    assert ("host", "psi_io_some_avg10", 1.5) in sampler.parse_pressure("io", psi)
    assert ("host", "psi_io_full_total", 70.0) in sampler.parse_pressure("io", psi)
    assert sampler.parse_loadavg("27.1 30.2 31.3 4/900 123")[0] == ("host", "loadavg_1m", 27.1)


def test_warm_up_then_flat_memory_is_not_a_leak(summarize):
    values = [1000.0, 1500.0, 1900.0, 2000.0] + [2000.0] * 8

    assert summarize.second_half_growth(values) == pytest.approx(0.0, abs=1e-9)


def test_memory_still_rising_in_the_second_half_is_a_leak(summarize):
    values = [1000.0] * 4 + [1000.0 + 100 * i for i in range(8)]

    verdict = summarize.Verdict()
    got = summarize.memory_verdict("mem_bytes:backend", values, _limits()["sampler"], verdict)

    assert got == "**FAIL**"
    assert "second half" in verdict.failures[0]


def test_too_few_memory_samples_are_reported_not_passed(summarize):
    verdict = summarize.Verdict()

    got = summarize.memory_verdict("mem_bytes:x", [1.0, 9.0], _limits()["sampler"], verdict)

    assert got == "too few"
    assert verdict.failures == []


def test_the_slow_stream_is_judged_after_its_designed_delay(summarize):
    limits = _limits()

    slow = summarize.limits_for("stream", "mock-slow first token", limits)
    fast = summarize.limits_for("stream", "mock-gpt first token", limits)

    assert fast == {"p95_ms": 5000}
    assert slow == {"p95_ms": 5000 + limits["stream"]["slow_first_token_delay_ms"]}


def test_only_the_login_row_gets_the_login_limit(summarize):
    limits = _limits()

    assert summarize.limits_for("write", "login", limits)["p95_ms"] == 800
    assert summarize.limits_for("write", "comments.create", limits)["p95_ms"] == 500
    assert (
        summarize.limits_for("read", "login", limits)["p95_ms"] == 300
    )  # a GET named login is not the login
