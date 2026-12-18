"""``scripts/bench/perf/load/fault_inject.py``: the self-healing acceptance run's parts that need no stack.

The run itself restarts and stops a ``--fresh`` stack's engine under load (a wave run); these
pin what it reads, how it judges, which statuses and task types it counts, and that it refuses
anything but an isolated stack.
"""

from __future__ import annotations

import importlib.util
import sys

import pytest

from app.tasks.engine_roles.engine_role_targets import redrive_targets
from tests.fixtures.locust_stub import LOAD_DIR

pytestmark = pytest.mark.unit


@pytest.fixture
def fault_inject(monkeypatch):
    monkeypatch.syspath_prepend(str(LOAD_DIR))
    for dep in ("scenario", "sampler", "fault_inject"):
        spec = importlib.util.spec_from_file_location(dep, LOAD_DIR / f"{dep}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, dep, module)
        spec.loader.exec_module(module)
    return sys.modules["fault_inject"]


def test_counts_parse_psql_rows_and_default_missing_statuses_to_zero(fault_inject):
    assert fault_inject.parse_counts("waiting,3\npending,1\n") == {
        "waiting": 3,
        "pending": 1,
        "in_progress": 0,
    }
    assert fault_inject.parse_counts("") == {"waiting": 0, "pending": 0, "in_progress": 0}


def test_healed_means_nothing_waits(fault_inject):
    assert fault_inject.is_healed({"waiting": 0, "pending": 4, "in_progress": 1})
    assert not fault_inject.is_healed({"waiting": 1, "pending": 0, "in_progress": 0})


def test_it_counts_exactly_the_task_types_that_can_wait(fault_inject):
    assert set(fault_inject.TASK_TYPES) == set(redrive_targets())


def test_it_refuses_a_stack_that_is_not_fresh(fault_inject, tmp_path, capsys):
    assert fault_inject.main(["--fresh", "no-such-stack", "--out", str(tmp_path)]) == 2
    assert "no-such-stack" in capsys.readouterr().err
