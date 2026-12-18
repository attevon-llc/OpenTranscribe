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
    (tmp_path / "scripts" / "guards").mkdir(parents=True, exist_ok=True)
    shutil.copy(
        _REPO / "scripts" / "guards" / "audit-route-coverage.py", tmp_path / "scripts" / "guards"
    )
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


def test_a_docstring_or_a_patch_target_that_only_names_a_task_is_not_a_test_of_it(
    tmp_path: Path,
) -> None:
    tests = (
        '"""Notes: t.unused and unused_task are mentioned here, never run."""\n'
        "TABLE = {'t.unused': 'unused_task'}\n"
        "def test_a(monkeypatch):\n"
        '    """Covers unused_task (t.unused)."""\n'
        '    monkeypatch.setattr("app.tasks.jobs.unused_task", lambda: None)\n'
        "    fake = {'unused_task': 1}\n"
        "    assert fake\n"
    )
    found = _findings(_tree(tmp_path, **{"backend/tests/test_jobs.py": tests}))
    assert "task-no-test::t.unused" in found


@pytest.mark.parametrize(
    "body",
    [
        "unused_task()",
        "unused_task.run()",
        "unused_task.apply(args=[1])",
        "jobs.unused_task.delay(1)",
        "sent.assert_called_once_with('t.unused')",
        "assert sent == ['t.unused']",
    ],
)
def test_a_call_a_run_or_an_asserted_dispatch_is_a_test(tmp_path: Path, body: str) -> None:
    tests = f"def test_a(jobs, sent):\n    {body}\n"
    found = _findings(_tree(tmp_path, **{"backend/tests/test_jobs.py": tests}))
    assert "task-no-test::t.unused" not in found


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


MATCHER_SPEC = json.dumps(
    {
        "paths": {
            "/api/items/{item_id}": {"get": {}, "delete": {}},
            "/api/items/search": {"post": {}},
            "/api/items/{item_id}/edit": {"put": {}},
            "/api/things/{thing_id}": {"get": {}},
            "/health": {"get": {}},
            "/api/docs-only/{doc_id}": {"get": {}},
            "/api/launcher/start": {"post": {}},
            "/api/tooling/hit": {"get": {}},
            "/api/dup/all": {"delete": {}},
            "/api/dup/other": {"get": {}},
        }
    }
)


def _no_caller(tmp_path: Path, **files: str) -> set[str]:
    found = _findings(_tree(tmp_path, **{"backend/openapi.json": MATCHER_SPEC, **files}))
    return {f.split("::", 1)[1] for f in found if f.startswith("endpoint-no-caller::")}


def test_g1_a_one_segment_tail_credits_only_a_route_that_ends_in_that_literal(
    tmp_path: Path,
) -> None:
    ts = "const a = `${x}/edit`;\nconst b = `(${phase.done}/${phase.total})`;\n"
    missing = _no_caller(tmp_path, **{"frontend/src/lib/api/t.ts": ts})
    assert "PUT /api/items/{item_id}/edit" not in missing
    assert "GET /api/things/{thing_id}" in missing, "a UI label is not a call"
    assert "DELETE /api/items/{item_id}" in missing


def test_g1b_a_label_template_that_starts_with_a_placeholder_is_not_a_call(
    tmp_path: Path,
) -> None:
    ts = "const l = `${labelFor($t, KEYS, k)} (${\n  phase.done\n}/${phase.total})`;\n"
    missing = _no_caller(tmp_path, **{"frontend/src/lib/api/t.ts": ts})
    assert "GET /api/things/{thing_id}" in missing, "a label with spaces and parentheses is no URL"
    assert "DELETE /api/items/{item_id}" in missing


def test_g2_a_literal_does_not_credit_a_parameter_route_when_a_literal_route_spells_it(
    tmp_path: Path,
) -> None:
    ts = "axios.post('/items/search');\naxios.get('/things/abc');\n"
    missing = _no_caller(tmp_path, **{"frontend/src/lib/api/t.ts": ts})
    assert "POST /api/items/search" not in missing
    assert "GET /api/items/{item_id}" in missing, "search is the literal route, not an id"
    assert "GET /api/things/{thing_id}" not in missing, "no literal route: a literal id is a call"


def test_g3_the_http_method_must_agree(tmp_path: Path) -> None:
    ts = "axios.get(`/items/${id}`);\nfetch('/things/x', { method: 'DELETE' });\n"
    missing = _no_caller(tmp_path, **{"frontend/src/lib/api/t.ts": ts})
    assert "GET /api/items/{item_id}" not in missing
    assert "DELETE /api/items/{item_id}" in missing, "only GET is called"
    assert "GET /api/things/{thing_id}" in missing, "only DELETE is called"


def test_g3b_the_verb_is_read_from_the_whole_call_however_it_is_wrapped(tmp_path: Path) -> None:
    one_line = "fetch(`/things/${id}`, { method: 'DELETE' });\nx({ method: 'put', url: `/items/${id}/edit` });\n"
    wrapped = (
        "fetch(\n  `/things/${id}`,\n  {\n    method: 'DELETE',\n  }\n);\n"
        "x({\n  method: 'put',\n  url: `/items/${id}/edit`,\n});\n"
        "axios.delete(\n  `/items/${id}`\n);\n"
        "function later() {\n  const u = '/dup/other';\n  return { method: 'POST' };\n}\n"
    )
    for name, ts in (("one", one_line), ("wrapped", wrapped)):
        missing = _no_caller(tmp_path / name, **{"frontend/src/lib/api/t.ts": ts})
        assert "GET /api/things/{thing_id}" in missing, f"{name}: only DELETE is called"
        assert "PUT /api/items/{item_id}/edit" not in missing, name
    assert "GET /api/items/{item_id}" in missing, "the wrapped axios call is a DELETE"
    assert "DELETE /api/items/{item_id}" not in missing
    assert "GET /api/dup/other" not in missing, "a verb in the same block is not this URL's verb"


def test_g3c_a_template_wrapped_inside_a_placeholder_is_still_one_literal(tmp_path: Path) -> None:
    ts = "axios.put(`/items/${\n  item.id\n}/edit`);\nconst label = `a\nb ${x}/edit`;\n"
    missing = _no_caller(tmp_path, **{"frontend/src/lib/api/t.ts": ts})
    assert "PUT /api/items/{item_id}/edit" not in missing
    assert "GET /api/items/{item_id}" in missing


def test_g4_a_base_constant_means_its_nearest_preceding_definition(tmp_path: Path) -> None:
    ts = (
        "class A {\n  BASE = '/dup';\n  other = () => axios.get(`${this.BASE}/other`);\n}\n"
        "class B {\n  BASE = '/items';\n  all = () => axios.delete(`${this.BASE}/all`);\n}\n"
    )
    missing = _no_caller(tmp_path, **{"frontend/src/lib/api/t.ts": ts})
    assert "DELETE /api/dup/all" in missing, "B.BASE is /items, not /dup"
    assert "GET /api/dup/other" not in missing


def test_g5_a_bare_root_path_is_a_caller(tmp_path: Path) -> None:
    probe = {"scripts/probe.sh": "curl localhost/health\n"}
    assert "GET /health" not in _no_caller(tmp_path, **probe)


def test_g6_route_test_and_benchmark_tools_are_not_callers(tmp_path: Path) -> None:
    missing = _no_caller(
        tmp_path,
        **{
            "scripts/audit-route-coverage2.py": "X = '/api/tooling/hit'\n",
            "scripts/bench/perf/load/routes.py": "X = '/api/tooling/hit'\n",
        },
    )
    assert "GET /api/tooling/hit" in missing


def test_g10_a_documented_method_and_path_without_the_api_prefix_is_a_caller(
    tmp_path: Path,
) -> None:
    doc = "Call `POST /launcher/start` and GET /docs-only/{doc_id}.\n"
    missing = _no_caller(tmp_path, **{"docs-site/docs/x.md": doc})
    assert "POST /api/launcher/start" not in missing
    assert "GET /api/docs-only/{doc_id}" not in missing


def test_g11_the_root_launchers_are_callers(tmp_path: Path) -> None:
    missing = _no_caller(tmp_path, **{"opentr.sh": "curl localhost/api/launcher/start\n"})
    assert "POST /api/launcher/start" not in missing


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
