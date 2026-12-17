"""Tests for the endpoint and task usage ratchet in ``scripts/guards/check_usage.py``."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_usage.py"
REASON = "no caller or test reaches it when the guard landed; BE-7 and JOB-3 burn it down"


def _load():
    spec = importlib.util.spec_from_file_location("_guard_usage_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()

TASKS = """
from celery import shared_task
from app.core.names import IMPORTED_TASK
from app.celery import celery_app

LOCAL_TASK = "t.local"

@celery_app.task(name="t.literal")
def literal_task(): ...

@celery_app.task(bind=True, name=LOCAL_TASK)
def local_task(self): ...

@shared_task(name=IMPORTED_TASK)
def imported_task(): ...

@celery_app.task(name="t.unused")
def unused_task(): ...

@celery_app.task(name="t.beat")
def beat_task(): ...

@celery_app.task(name="t.by_name")
def by_name_task(): ...

@celery_app.task(name="t.routed_only")
def routed_only_task(): ...
"""
SERVICE = """
from app.tasks.jobs import literal_task as lt, local_task
from app.core.names import IMPORTED_TASK

def go(celery_app):
    lt.delay(1)
    local_task.apply_async(args=[1])
    celery_app.send_task("t.by_name")
    dispatch(IMPORTED_TASK)
"""
ROUTES = '{"t.routed_only": {"queue": "x"}}\nTASK_ROUTES = {"t.routed_only": {"queue": "x"}}\n'
BEAT = 'BEAT = {"x": {"task": "t.beat", "schedule": 5}}\n'
TEST = 'def test_it(client):\n    client.get("/api/files/abc")\n    client.post("/api/files")\n'
PLANNED = {
    "backend/openapi.json": json.dumps(
        {
            "paths": {
                "/api/files": {"post": {}, "get": {}},
                "/api/files/{file_uuid}": {"get": {}},
                "/api/files/{file_uuid}/rename": {"put": {}},
                "/api/admin/orphan": {"delete": {}},
                "/api/admin/{name}/status": {"get": {}},
                "/health/live": {"get": {}},
            }
        }
    ),
    "backend/app/tasks/jobs.py": TASKS,
    "backend/app/core/names.py": 'IMPORTED_TASK = "t.imported"\n',
    "backend/app/service.py": SERVICE,
    "backend/app/core/routing.py": ROUTES,
    "backend/app/core/beat.py": BEAT,
    "backend/tests/test_files.py": TEST,
    "frontend/src/lib/api/files.ts": (
        "const BASE = '/files';\n"
        "export const a = (id: string) => axios.get(`${BASE}/${id}`);\n"
        "export const b = () => axios.get(`${other}/admin/anything/status`);\n"
        "export const c = (id: string) => axios.put(`${BASE}/${id}/rename`);\n"
        "export const d = () => axios.get(BASE);\n"
    ),
    "scripts/probe.sh": "curl -fsS localhost/health/live\n",
    "docs-site/docs/api.md": "Call `POST /api/files` to upload.\n",
}


def _tree(tmp_path: Path, **override: str | None) -> Path:
    files = {**PLANNED, **override}
    for name, text in files.items():
        if text is None:
            continue
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    shutil.copy(_REPO / "scripts" / "audit-route-coverage.py", tmp_path / "scripts")
    return tmp_path


def _findings(root: Path) -> set[str]:
    return set(guard.scan(root))


def test_endpoints_and_tasks_nothing_uses_are_found(tmp_path: Path) -> None:
    found = _findings(_tree(tmp_path))
    assert "endpoint-no-caller::DELETE /api/admin/orphan" in found
    assert "endpoint-no-test::DELETE /api/admin/orphan" in found
    assert "task-no-caller::t.unused" in found
    assert "task-no-caller::t.routed_only" in found, "a routing table is not a caller"


def test_callers_are_recognised(tmp_path: Path) -> None:
    found = _findings(_tree(tmp_path))
    # frontend: constant base, a variable base, a doc page, a script
    for name in (
        "GET /api/files",
        "GET /api/files/{file_uuid}",
        "PUT /api/files/{file_uuid}/rename",
        "GET /api/admin/{name}/status",
        "POST /api/files",
        "GET /health/live",
    ):
        assert f"endpoint-no-caller::{name}" not in found, name
    # tasks: .delay through an alias, .apply_async, send_task by name, a constant, beat
    for task in ("t.literal", "t.local", "t.by_name", "t.imported", "t.beat"):
        assert f"task-no-caller::{task}" not in found, task


SHAPE_TASKS = """
from app.celery import celery_app

@celery_app.task(name="s.by_local_import")
def by_local_import_task(): ...

@celery_app.task(name="s.as_object")
def as_object_task(): ...

@celery_app.task(name="s.delay_callable")
def delay_callable_task(): ...

@celery_app.task(name="s.truly_unused")
def truly_unused_task(): ...
"""
SHAPE_CALLERS = """
from app.tasks.shapes import as_object_task, delay_callable_task

def notify(user):
    from app.core.shape_names import LOCAL_IMPORT_TASK

    dispatch_mail(LOCAL_IMPORT_TASK, user)

def start(queue):
    queue(as_object_task, 1)
    submit(enqueue=delay_callable_task.delay)
"""


@pytest.mark.parametrize("task", ["s.by_local_import", "s.as_object", "s.delay_callable"])
def test_dispatch_shapes_are_callers(tmp_path: Path, task: str) -> None:
    root = _tree(
        tmp_path,
        **{
            "backend/app/tasks/shapes.py": SHAPE_TASKS,
            "backend/app/core/shape_names.py": 'LOCAL_IMPORT_TASK = "s.by_local_import"\n',
            "backend/app/shape_callers.py": SHAPE_CALLERS,
        },
    )
    found = _findings(root)
    assert f"task-no-caller::{task}" not in found
    assert "task-no-caller::s.truly_unused" in found


def test_a_task_no_test_names_is_found_and_a_named_one_is_not(tmp_path: Path) -> None:
    tests = (
        "from app.tasks.jobs import literal_task\n"
        "def test_a(): literal_task()\n"
        'def test_b(): assert "t.by_name"\n'
    )
    found = _findings(_tree(tmp_path, **{"backend/tests/test_jobs.py": tests}))
    assert "task-no-test::t.unused" in found
    assert "task-no-test::t.literal" not in found, "named by its function"
    assert "task-no-test::t.by_name" not in found, "named by its task name"


def test_a_planted_untested_task_fails_the_guard(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    base = tmp_path / "baseline.txt"
    base.write_text("".join(f"{k}\t1\t{REASON}\n" for k in sorted(guard.scan(root))))
    argv = ["--root", str(root), "--baseline", str(base)]
    assert guard.main(argv) == 0
    (root / "backend/app/tasks/planted.py").write_text(
        'from app.celery import celery_app\n@celery_app.task(name="t.planted")\ndef p(): ...\n'
    )
    (root / "backend/app/caller.py").write_text("from app.tasks.planted import p\np.delay()\n")
    assert guard.main(argv) == 1  # called, so only task-no-test can be the finding


def test_a_test_request_covers_only_its_method_and_path(tmp_path: Path) -> None:
    found = _findings(_tree(tmp_path))
    assert "endpoint-no-test::GET /api/files/{file_uuid}" not in found
    assert "endpoint-no-test::POST /api/files" not in found
    assert "endpoint-no-test::GET /api/files" in found, "a POST test does not cover the GET route"


def test_a_planted_uncalled_endpoint_and_task_fail_the_guard(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    base = tmp_path / "baseline.txt"
    base.write_text("".join(f"{k}\t1\t{REASON}\n" for k in sorted(guard.scan(root))))
    argv = ["--root", str(root), "--baseline", str(base)]
    assert guard.main(argv) == 0
    spec = json.loads((root / "backend/openapi.json").read_text())
    spec["paths"]["/api/planted/new"] = {"get": {}}
    (root / "backend/openapi.json").write_text(json.dumps(spec))
    (root / "backend/app/tasks/planted.py").write_text(
        'from app.celery import celery_app\n@celery_app.task(name="t.planted")\ndef p(): ...\n'
    )
    assert guard.main(argv) == 1
    assert guard.main([*argv, "--empty"]) == 1


def test_a_task_name_that_cannot_be_resolved_fails_closed(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        **{
            "backend/app/tasks/dynamic.py": (
                "from app.celery import celery_app\n"
                '@celery_app.task(name=f"t.{prefix}")\ndef d(): ...\n'
            )
        },
    )
    with pytest.raises(guard.bl.ScanError, match="cannot be resolved"):
        guard.scan(root)
    assert guard.main(["--root", str(root)]) == 2


def test_missing_inputs_fail_closed(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "backend/openapi.json").write_text("{}")
    assert guard.main(["--root", str(root)]) == 2
    empty = tmp_path / "empty"
    empty.mkdir()
    assert guard.main(["--root", str(empty)]) == 2


@pytest.mark.parametrize(
    ("literal", "wanted"),
    [
        ("/files/${id}", ("", "api", "files", "\x00")),
        ("/api/files/{file_uuid}/x?y=1", ("", "api", "files", "\x00", "x")),
    ],
)
def test_api_segments(literal: str, wanted: tuple[str, ...]) -> None:
    assert guard._api_segments(literal) == wanted


def test_a_recorded_exception_is_left_out_and_a_stale_one_fails_closed(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    allow = root / "scripts" / "guards" / "allowlists" / "usage.txt"
    allow.parent.mkdir(parents=True)
    key = "task-no-caller::t.unused"
    allow.write_text(
        f"{key}\t1\textension-seam: dispatched by a deployment that is not in this repo\n"
    )
    assert key not in guard.scan(root)
    allow.write_text("task-no-caller::t.gone\t1\textension-seam: a task that no longer exists\n")
    with pytest.raises(guard.bl.ScanError, match="no finding left"):
        guard.scan(root)
