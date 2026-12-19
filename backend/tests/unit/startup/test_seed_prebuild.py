"""The xdist controller builds the shared plan world while the workers collect (opt-in).

``run-backend-tests.sh --throwaway-db`` exports ``OT_TEST_PREBUILD_SEEDS=1`` once its database is
migrated; ``seed_cache.pytest_sessionstart`` then runs ``prebuild_seeds`` in a thread in the
controller only. A failure there is reported, never raised: the ``seeded_db`` fixture repeats the
same build under the same lock and fails the test with the reason.
"""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.fixtures import seed_cache

pytestmark = pytest.mark.unit


def _session(*, worker: bool = False, numprocesses: int | None = 4, collectonly: bool = False):
    option = SimpleNamespace(numprocesses=numprocesses, collectonly=collectonly)
    config = SimpleNamespace(option=option)
    if worker:
        config.workerinput = {"workerid": "gw0"}
    return SimpleNamespace(config=config)


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def fake() -> list[str]:
        seen.append(threading.current_thread().name)
        return ["ot_seed_0123456789abcdef"]

    monkeypatch.setattr(seed_cache, "prebuild_seeds", fake)
    monkeypatch.setattr(seed_cache, "_PREBUILD", [])
    monkeypatch.setenv(seed_cache.PREBUILD_ENV, "1")
    return seen


def _run(session) -> None:
    seed_cache.pytest_sessionstart(session)
    seed_cache.pytest_sessionfinish(session)


def test_the_controller_builds_in_a_thread(calls: list[str]) -> None:
    _run(_session())
    assert calls == ["seed-prebuild"]


@pytest.mark.parametrize(
    "session",
    [
        _session(worker=True),
        _session(numprocesses=None),
        _session(numprocesses=0),
        _session(collectonly=True),
    ],
    ids=["xdist-worker", "no-xdist", "n0", "collect-only"],
)
def test_nothing_is_built_outside_an_xdist_controller_run(calls: list[str], session) -> None:
    _run(session)
    assert calls == []


def test_nothing_is_built_without_the_opt_in(
    calls: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(seed_cache.PREBUILD_ENV)
    _run(_session())
    assert calls == []


def test_a_failed_prebuild_is_reported_not_raised(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken() -> list[str]:
        raise seed_cache.TemplateUnavailableError("role 'x' has neither CREATEDB nor SUPERUSER")

    monkeypatch.setattr(seed_cache, "prebuild_seeds", broken)
    monkeypatch.setattr(seed_cache, "_PREBUILD", [])
    monkeypatch.setenv(seed_cache.PREBUILD_ENV, "1")
    _run(_session())
    assert "controller prebuild failed" in capsys.readouterr().err


def test_the_prebuilt_seeds_resolve_to_the_world_the_plan_modules_declare() -> None:
    import importlib

    seeds = [
        getattr(importlib.import_module(module), attribute)
        for module, attribute in (spec.split(":") for spec in seed_cache.PREBUILD_SEEDS)
    ]
    assert seeds, "nothing is prebuilt"
    assert all(isinstance(seed, seed_cache.Seed) for seed in seeds)


def test_the_throwaway_runner_opts_in_after_migrating() -> None:
    runner = (Path(__file__).resolve().parents[4] / "scripts/test/run-backend-tests.sh").read_text()
    provision = runner.index('tpg_provision "$PY_BIN"')
    assert runner.index('export OT_TEST_PREBUILD_SEEDS="${OT_TEST_PREBUILD_SEEDS:-1}"') > provision


def test_the_gate_unit_phase_prebuilds_the_seeds_on_the_migrated_stack_database() -> None:
    gate = (
        Path(__file__).resolve().parents[4] / "scripts/test/run-integration-tests.sh"
    ).read_text()
    unit = gate.index('run_phase_watching_skips "Unit/API suite"')
    fips = gate.index('run_phase_watching_skips "Security suites (FIPS_MODE=true)"')
    assert "OT_TEST_PREBUILD_SEEDS=1" in gate[unit:fips].split("--junitxml")[0]
    # The FIPS subset builds no plan world, so a prebuild there would only cost a build.
    assert "OT_TEST_PREBUILD_SEEDS" not in gate[fips : fips + 600]
