"""The default deployment's worst-case connection count fits inside Postgres.

Concurrency audit F9 (``docs/design/concurrency_foundations_plan.md``). A SQLAlchemy
``QueuePool`` holds ``pool_size`` connections and opens up to ``max_overflow`` more
("Connection Pooling", https://docs.sqlalchemy.org/en/20/core/pooling.html), and the pool
belongs to one PROCESS: a Celery prefork worker is a MainProcess plus ``--concurrency``
children, and each child builds its own pool after the fork
(``core/celery_worker_lifecycle.py``). A threads-pool worker is one process whose threads
share one pool. So the worst case is

    sum over services of (pool_size + max_overflow) x processes

and it must stay within ``max_connections`` minus the slots Postgres keeps for superusers
(``superuser_reserved_connections``, default 3, plus ``reserved_connections``, default 0;
"Connections and Authentication", https://www.postgresql.org/docs/17/runtime-config-connection.html),
or the last process to connect, the API included, gets ``FATAL: sorry, too many clients
already``. The defaults used to reach 270 against 200.

This reads ``docker-compose.yml`` itself, every service including the profile-gated ones,
with each ``${VAR:-default}`` resolved to its default, so a change to a pool size, a
``--concurrency`` default, a ``--pool`` default or ``max_connections`` is re-checked.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.constants.audit import AUDIT_SPOOL_MAX_OVERFLOW
from app.core.constants.audit import AUDIT_SPOOL_POOL_SIZE
from app.core.settings.settings_capacity import CapacitySettings
from tests.fixtures.env_documented import reference_default

_REPO = Path(__file__).resolve().parents[4]
_COMPOSE = _REPO / "docker-compose.yml"

#: Postgres defaults for the slots ordinary roles cannot use (PostgreSQL 17 docs).
SUPERUSER_RESERVED_CONNECTIONS = 3
RESERVED_CONNECTIONS = 0

CODED_API_POOL_SIZE = int(CapacitySettings.model_fields["DB_POOL_SIZE"].default)
CODED_API_MAX_OVERFLOW = int(CapacitySettings.model_fields["DB_MAX_OVERFLOW"].default)

_DEFAULT = re.compile(r"\$\{(\w+)(?::?-([^}]*))?\}")


def _resolve(value: str) -> str:
    """Replace each ``${VAR:-default}`` with its default (nested defaults included)."""
    previous = None
    while previous != value:
        previous = value
        value = _DEFAULT.sub(lambda m: m.group(2) or "", value)
    return value


def _flag(command: str, name: str) -> str | None:
    match = re.search(rf"--{name}[= ](\S+)", command)
    return match.group(1) if match else None


def _environment(service: dict[str, Any]) -> dict[str, str]:
    env = service.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env if "=" in item)
    return {key: _resolve(str(value)) for key, value in env.items()}


#: Lane C's readiness probe holds one connection per API process (app/db/probe_engine.py), on
#: top of the request pool, so it counts against the budget.
READINESS_CONNECTIONS_PER_PROCESS = 1

#: The audit spool's pool (services/audit/audit_spool.py) is installed by the API only, one pool per
#: API process, on top of the request pool. Celery workers do not install it: no request waits
#: on a worker's event, so they index synchronously and hold no spool connection.
SPOOL_CONNECTIONS_PER_PROCESS = AUDIT_SPOOL_POOL_SIZE + AUDIT_SPOOL_MAX_OVERFLOW


def _api_rows(service: dict[str, Any]) -> tuple[int, int]:
    """``(connections per API process, processes)`` as the container resolves them.

    Read from the backend service's compose environment, not the coded ``Settings`` defaults:
    those describe a bare process, while the container sets its own pool and process count.
    """
    env = _environment(service)
    # The API pool is not restated in compose: it is the coded default unless the file sets it.
    pool = int(env.get("DB_POOL_SIZE", CODED_API_POOL_SIZE)) + int(
        env.get("DB_MAX_OVERFLOW", CODED_API_MAX_OVERFLOW)
    )
    return (
        pool + READINESS_CONNECTIONS_PER_PROCESS + SPOOL_CONNECTIONS_PER_PROCESS,
        int(env["UVICORN_WORKERS"]),
    )


def budget_rows(compose: dict[str, Any]) -> list[tuple[str, int, int]]:
    """``(service, pool capacity, processes)`` for every service that opens app connections."""
    rows: list[tuple[str, int, int]] = []
    for name, service in compose["services"].items():
        command = service.get("command") or ""
        if isinstance(command, list):
            command = " ".join(command)
        command = _resolve(" ".join(str(command).split()))
        env = _environment(service)
        if name == "backend":
            # UVICORN_WORKERS uvicorn processes, each with its own pool and probe connection.
            per_process, workers = _api_rows(service)
            rows.append((name, per_process, workers))
            continue
        if name == "internal-rpc":
            # One process; its handlers run on a bounded thread pool over this pool.
            rows.append((name, int(env["DB_POOL_SIZE"]) + int(env["DB_MAX_OVERFLOW"]), 1))
            continue
        if "celery" not in command or (" worker" not in command and " beat" not in command):
            continue
        assert "DB_POOL_SIZE" in env and "DB_MAX_OVERFLOW" in env, (
            f"{name} runs Celery without a sized pool; it would get the API's coded pool per process"
        )
        capacity = int(env["DB_POOL_SIZE"]) + int(env["DB_MAX_OVERFLOW"])
        processes = 1
        if " worker" in command and (_flag(command, "pool") or "prefork") == "prefork":
            processes += int(_flag(command, "concurrency") or 0)
        rows.append((name, capacity, processes))
    return rows


#: Overlays that add a worker's command; merged so its process count is counted too.
_WORKER_OVERLAYS = (_REPO / "deploy/compose/docker-compose.gpu-scale.yml",)


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    """The base file, with each worker overlay's ``command`` laid over its service."""
    merged: dict[str, Any] = yaml.safe_load(_COMPOSE.read_text())
    for overlay in _WORKER_OVERLAYS:
        for name, service in (yaml.safe_load(overlay.read_text())["services"] or {}).items():
            if "command" in service and name in merged["services"]:
                merged["services"][name]["command"] = service["command"]
    return merged


def _max_connections(compose: dict[str, Any]) -> int:
    command = _resolve(" ".join(str(compose["services"]["postgres"]["command"]).split()))
    value = re.search(r"max_connections=(\d+)", command)
    assert value, "postgres no longer sets max_connections"
    for reserved in ("superuser_reserved_connections", "reserved_connections"):
        assert reserved not in command, f"{reserved} is set; this test assumes the default"
    return int(value.group(1))


def test_the_worst_case_fits_inside_max_connections(compose) -> None:
    rows = budget_rows(compose)
    total = sum(capacity * processes for _, capacity, processes in rows)
    usable = _max_connections(compose) - SUPERUSER_RESERVED_CONNECTIONS - RESERVED_CONNECTIONS
    table = "\n".join(f"  {n}: {c} x {p} = {c * p}" for n, c, p in rows)
    assert total <= usable, (
        f"worst-case connections {total} > {usable} usable of max_connections:\n{table}"
    )


def test_the_scan_sees_every_worker(compose) -> None:
    """The budget is only as good as the rows it found; a parser miss would read as headroom."""
    rows = {name: (capacity, processes) for name, capacity, processes in budget_rows(compose)}
    assert {"backend", "celery-beat", "celery-worker-gpu-scaled"} <= set(rows)
    # The five prefork services fork one pool per child.
    for prefork in (
        "celery-download-worker",
        "celery-cpu-worker",
        "celery-cloud-asr-worker",
        "celery-nlp-worker",
        "celery-embedding-worker",
    ):
        assert rows[prefork][1] > 1, f"{prefork} was not read as prefork: {rows[prefork]}"
    # The threads-pool workers are one process each.
    for threaded in ("celery-worker", "celery-redaction", "celery-worker-gpu-scaled"):
        assert rows[threaded][1] == 1, rows[threaded]


#: The home layout of the tiny and small footprints (FP-2). It is not one of
#: ``_WORKER_OVERLAYS``: those lay their commands over the standard layout's worst case, and the
#: home commands would replace the standard CPU worker's eight processes with fewer.
_HOME_OVERLAY = _REPO / "deploy/compose/docker-compose.home.yml"
_FOOTPRINTS = _REPO / "deploy/footprints.tsv"
#: footprints.tsv column -> the variable the home overlay interpolates.
_HOME_VARIABLES = {
    "cpu_worker_concurrency": "OT_HOME_CPU_CONCURRENCY",
    "io_worker_concurrency": "OT_HOME_IO_CONCURRENCY",
    "flower": "OT_HOME_FLOWER_REPLICAS",
    "docs": "OT_HOME_DOCS_REPLICAS",
}


def _home_rows() -> list[dict[str, str]]:
    lines = [
        line.split("\t")
        for line in _FOOTPRINTS.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    header, rows = lines[0], [dict(zip(lines[0], row, strict=True)) for row in lines[1:]]
    assert "layout" in header
    return [row for row in rows if row["layout"] == "home"]


def home_compose(row: dict[str, str]) -> dict[str, Any]:
    """The base file with the home overlay's commands, and without the services it turns off.

    The row's values stand in for the overlay's ``${OT_HOME_*:-default}``, as the footprint
    library exports them; a service at zero replicas (or ``scale: 0``) opens no connection.
    """
    text = _HOME_OVERLAY.read_text()
    for column, variable in _HOME_VARIABLES.items():
        text = re.sub(rf"\$\{{{variable}:-[^}}]*\}}", row[column], text)
    merged: dict[str, Any] = yaml.safe_load(_COMPOSE.read_text())
    for name, service in (yaml.safe_load(text)["services"] or {}).items():
        if "command" in service:
            merged["services"][name]["command"] = service["command"]
        if "deploy" in service:
            merged["services"][name]["deploy"] = service["deploy"]

    def runs(service: dict[str, Any]) -> bool:
        count = (service.get("deploy") or {}).get("replicas", service.get("scale", 1))
        return int(_resolve(str(count))) > 0

    merged["services"] = {name: s for name, s in merged["services"].items() if runs(s)}
    return merged


def test_the_home_layout_fits_inside_max_connections() -> None:
    home = _home_rows()
    assert [row["footprint"] for row in home] == ["tiny", "small"]
    for row in home:
        merged = home_compose(row)
        rows = {name: (capacity, processes) for name, capacity, processes in budget_rows(merged)}
        # The merged workers fork their row's concurrency; the absorbed services are gone.
        assert rows["celery-cpu-worker"][1] == int(row["cpu_worker_concurrency"]) + 1
        assert rows["celery-download-worker"][1] == int(row["io_worker_concurrency"]) + 1
        assert not {"celery-nlp-worker", "celery-redaction", "celery-cloud-asr-worker"} & set(rows)
        total = sum(capacity * processes for capacity, processes in rows.values())
        usable = _max_connections(merged) - SUPERUSER_RESERVED_CONNECTIONS - RESERVED_CONNECTIONS
        assert total <= usable, f"home {row['footprint']}: {total} > {usable}: {rows}"


def test_the_budget_arithmetic_catches_an_overrun() -> None:
    """A deliberately oversized service must fail the same comparison the real test makes."""
    oversized = {
        "services": {
            "postgres": {"command": "postgres -c max_connections=${PG_MAX_CONNECTIONS:-50}"},
            "backend": {
                "command": "uvicorn app.main:app",
                "environment": ["DB_POOL_SIZE=15", "DB_MAX_OVERFLOW=15", "UVICORN_WORKERS=2"],
            },
            "worker": {
                "command": "celery -A app.core.celery worker -Q cpu --concurrency=${C:-8}",
                "environment": ["DB_POOL_SIZE=${P:-2}", "DB_MAX_OVERFLOW=${O:-3}"],
            },
        }
    }
    rows = budget_rows(oversized)
    assert ("worker", 5, 9) in rows
    total = sum(capacity * processes for _, capacity, processes in rows)
    assert total > _max_connections(oversized) - SUPERUSER_RESERVED_CONNECTIONS


def test_env_example_matches_the_compose_defaults(compose) -> None:
    """The documented values are the ones the budget was computed from.

    They are documented as the defaults of the generated env reference page (plan 04 ENV-3
    moved these names out of the short ``.env.example``).
    """

    def documented(key: str) -> str:
        value = reference_default(key)
        assert value is not None, f"the env reference documents no default for {key}"
        return value

    assert documented("PG_MAX_CONNECTIONS") == str(_max_connections(compose))
    assert documented("WORKER_DB_POOL_SIZE") == "2"
    assert documented("WORKER_DB_MAX_OVERFLOW") == "0"
    assert documented("THREADED_WORKER_DB_MAX_OVERFLOW") == "3"
    env = _environment(compose["services"]["backend"])
    assert documented("DB_POOL_SIZE") == str(CODED_API_POOL_SIZE)
    assert documented("DB_MAX_OVERFLOW") == str(CODED_API_MAX_OVERFLOW)
    assert documented("UVICORN_WORKERS") == env["UVICORN_WORKERS"]


def test_more_api_workers_than_the_connection_budget_allows_fails(compose) -> None:
    """Negative control: eight workers on the default ``max_connections`` must overrun it."""
    eight = {**compose, "services": {k: dict(v) for k, v in compose["services"].items()}}
    backend = dict(eight["services"]["backend"])
    backend["environment"] = [
        item
        for item in backend["environment"]
        if not str(item).startswith(("UVICORN_WORKERS=", "DB_POOL_SIZE=", "DB_MAX_OVERFLOW="))
    ] + ["UVICORN_WORKERS=8", "DB_POOL_SIZE=15", "DB_MAX_OVERFLOW=15"]
    eight["services"]["backend"] = backend
    total = sum(capacity * processes for _, capacity, processes in budget_rows(eight))
    assert total > _max_connections(eight) - SUPERUSER_RESERVED_CONNECTIONS


def test_the_default_worker_count_is_two(compose) -> None:
    """Owner decision (scale plan Q1): two API processes, sized for an 8 GB host."""
    assert _api_rows(compose["services"]["backend"])[1] == 2


def test_the_spool_pool_is_counted_for_the_api_and_kept_small(compose) -> None:
    """The spool's engine is a second pool in every API process: it is in the API row, and
    it is no larger than the one INSERT-and-one-drainer-claim it serves."""
    request_pool = CODED_API_POOL_SIZE + CODED_API_MAX_OVERFLOW
    per_process, _ = _api_rows(compose["services"]["backend"])
    assert (
        per_process
        == request_pool + READINESS_CONNECTIONS_PER_PROCESS + SPOOL_CONNECTIONS_PER_PROCESS
    )
    assert (AUDIT_SPOOL_POOL_SIZE, AUDIT_SPOOL_MAX_OVERFLOW) == (1, 1)
