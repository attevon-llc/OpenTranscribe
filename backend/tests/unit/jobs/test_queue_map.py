"""The queue wiring: every queue has one consumer per compose layout, the page says so, and the
registered task count only falls.

``scripts/build/generate-queue-map.py`` reads ``TASK_ROUTES``, ``CeleryQueues`` and the ``-Q`` of
each worker in ``docker-compose.yml`` plus its overlays. Plans 05 and 14 read the worker split
from the page it writes.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from app.core.celery import celery_app

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "build" / "generate-queue-map.py"

#: The number of Celery tasks of this codebase. It may only go down: raise it for a new task
#: only with a plan that says why the task is not an existing one.
MAX_REGISTERED_TASKS = 135


def _load():
    spec = importlib.util.spec_from_file_location("_queue_map_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


qmap = _load()


def test_every_declared_queue_has_exactly_one_consumer_in_each_compose_layout():
    _, names = qmap.tasks_by_queue()
    assert qmap.problems(names) == []


def test_a_queue_nothing_consumes_is_reported():
    _, names = qmap.tasks_by_queue()
    bad = qmap.problems([*names, "planted-queue-with-no-worker"])
    assert any("planted-queue-with-no-worker" in line and "0 consumer" in line for line in bad)
    # one report per layout, so a layout that drops a worker cannot hide behind the others
    assert len([line for line in bad if "planted-queue" in line]) == len(qmap.OVERLAYS)


def test_the_gpu_queue_is_unstaffed_only_where_a_reason_is_written():
    assert set(qmap.UNSTAFFED) == {("lite", "gpu")}
    assert all(reason.strip() for reason in qmap.UNSTAFFED.values())
    assert qmap.consumers("lite").get("gpu") is None
    assert qmap.consumers("base")["gpu"][0]["service"] == "celery-worker"
    assert qmap.consumers("--gpu-scale")["gpu"][0]["service"] == "celery-worker-gpu-scaled"


def test_the_queue_map_page_is_current():
    assert qmap.PAGE.read_text(encoding="utf-8") == qmap.render(), (
        "run backend/venv/bin/python scripts/build/generate-queue-map.py"
    )


def test_the_registered_task_count_only_falls():
    celery_app.loader.import_default_modules()
    registered = [
        name
        for name, task in celery_app.tasks.items()
        if not name.startswith("celery.") and getattr(task, "__module__", "").startswith("app.")
    ]
    assert len(registered) <= MAX_REGISTERED_TASKS, (
        f"{len(registered)} tasks are registered; the ceiling is {MAX_REGISTERED_TASKS}"
    )
    assert len(registered) >= MAX_REGISTERED_TASKS - 10, (
        "lower MAX_REGISTERED_TASKS to the new count so the ratchet keeps its grip"
    )


@pytest.mark.parametrize("layout", list(qmap.OVERLAYS))
def test_a_layout_parse_finds_workers(layout):
    assert len(qmap.consumers(layout)) >= 8, "an empty parse would make the checks above vacuous"
