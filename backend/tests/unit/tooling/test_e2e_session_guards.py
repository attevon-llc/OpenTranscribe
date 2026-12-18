"""``tests/e2e/session_guards.py``: a session-aborting e2e guard stays legible under xdist.

Each test runs a real pytest session with ``-n 2`` in a subprocess (pytester), because the
defect only exists in the controller/worker protocol: a worker's ``pytest.exit`` reached the
controller as ``INTERNALERROR> AssertionError: ('<nodeid>', <WorkerController gw0>)`` with the
guard's message gone (2026-12-09: an ``allow_registration`` preflight read as a crash in
``test_media_playback.py``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_BACKEND = Path(__file__).resolve().parents[3]
_MESSAGE = "registration is OFF on this stack"

_TESTS = """
def test_one():
    pass

def test_two():
    pass
"""


def _run(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, conftest: str):
    monkeypatch.setenv("PYTHONPATH", str(_BACKEND))
    pytester.makeconftest(conftest)
    pytester.makepyfile(test_guarded=_TESTS)
    return pytester.runpytest_subprocess("-n", "2", "-p", "no:cacheprovider", "-p", "no:playwright")


def test_a_worker_exit_stops_the_run_with_its_message(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard that can only run on a worker (it needs the items) still reports its reason."""
    result = _run(
        pytester,
        monkeypatch,
        f"""
import pytest
from tests.e2e.session_guards import WorkerExitReporter

def pytest_configure(config):
    if hasattr(config, "workerinput"):
        config.pluginmanager.register(WorkerExitReporter(), "worker-exit-reporter")

@pytest.fixture(scope="session", autouse=True)
def guard():
    pytest.exit({_MESSAGE!r}, returncode=3)
""",
    )

    output = result.stdout.str() + result.stderr.str()
    assert "INTERNALERROR" not in output
    assert "Interrupted: pytest.exit on gw" in output
    assert _MESSAGE in output
    assert result.ret == pytest.ExitCode.INTERRUPTED


def test_the_controller_preflight_runs_once_and_exits_before_any_worker(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stack check runs in the controller only, and its exit is clean (code 3, message)."""
    calls = pytester.path / "calls.txt"
    result = _run(
        pytester,
        monkeypatch,
        f"""
import os
from pathlib import Path
from tests.e2e.session_guards import ControllerPreflight

def _check(config):
    with Path({str(calls)!r}).open("a") as out:
        out.write(f"{{os.getpid()}} {{hasattr(config, 'workerinput')}}\\n")
    return {_MESSAGE!r}

def pytest_configure(config):
    config.pluginmanager.register(ControllerPreflight(_check), "preflight")
""",
    )

    output = result.stdout.str() + result.stderr.str()
    assert "INTERNALERROR" not in output
    assert f"E2E preflight: {_MESSAGE}" in output
    assert result.ret == 3
    lines = calls.read_text().splitlines()
    assert len(lines) == 1, f"the check ran {len(lines)} times: {lines}"
    assert lines[0].endswith(" False"), f"the check ran on a worker: {lines[0]}"
    assert "created: 2/2 workers" not in output


def test_the_controller_preflight_passes_through_when_the_stack_is_fine(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A None from the check runs the suite normally on the workers."""
    result = _run(
        pytester,
        monkeypatch,
        """
from tests.e2e.session_guards import ControllerPreflight, WorkerExitReporter

def pytest_configure(config):
    if hasattr(config, "workerinput"):
        config.pluginmanager.register(WorkerExitReporter(), "worker-exit-reporter")
        return
    config.pluginmanager.register(ControllerPreflight(lambda config: None), "preflight")
""",
    )

    result.assert_outcomes(passed=2)
