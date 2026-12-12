"""Tests for ``scripts/guards/check_plan_coverage.py`` (every repository SQL site has a plan test)."""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[3]
_GUARD = _REPO / "scripts" / "guards" / "check_plan_coverage.py"


def _load() -> ModuleType:
    sys.path.insert(0, str(_GUARD.parent))
    spec = importlib.util.spec_from_file_location("check_plan_coverage_under_test", _GUARD)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()

QUERIES = "backend/app/services/file_queries.py"
REPO_FN = (
    "from sqlalchemy import select\n\n\n"
    "def list_files(db, user_id):\n    return db.execute(select(1).where(user_id)).all()\n\n\n"
    "def _helper(db):\n    return db.execute(select(1))\n"
)
PLAN_TEST = (
    "from app_plan import app_explain\n"
    "from app.services.file_queries import list_files\n\n\n"
    "def test_plan():\n    app_explain(list_files)\n"
)
PLAIN_TEST = (
    "from app.services.file_queries import list_files\n\n\n"
    "def test_it():\n    list_files(None, 1)\n"
)


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def _run(root: Path, baseline: Path, *extra: str) -> int:
    code: int = guard.main(["--root", str(root), "--baseline", str(baseline), *extra])
    return code


@pytest.mark.unit
def test_new_public_query_function_without_a_test_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {QUERIES: REPO_FN})
    assert guard.scan(root) == {QUERIES: 1}
    assert _run(root, tmp_path / "b.txt") == 1


@pytest.mark.unit
def test_naming_it_from_a_plan_test_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, {QUERIES: REPO_FN, "backend/tests/unit/test_plan.py": PLAN_TEST})
    assert guard.scan(root) == {}
    assert _run(root, tmp_path / "b.txt") == 0


@pytest.mark.unit
def test_naming_it_from_an_ordinary_test_still_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {QUERIES: REPO_FN, "backend/tests/unit/test_plain.py": PLAIN_TEST})
    assert guard.scan(root) == {QUERIES: 1}


@pytest.mark.unit
def test_import_app_plan_module_form_counts_as_a_plan_test(tmp_path: Path) -> None:
    test = (
        "import app_plan\nfrom app.services import file_queries\n\n\n"
        "def test_plan():\n    app_plan.run(file_queries.list_files)\n"
    )
    root = _tree(tmp_path, {QUERIES: REPO_FN, "backend/tests/unit/test_plan.py": test})
    assert guard.scan(root) == {}


@pytest.mark.unit
def test_reexport_through_init_counts(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "backend/app/repository/files.py": REPO_FN,
            "backend/app/repository/__init__.py": "from .files import list_files\n",
            "backend/tests/unit/test_plan.py": (
                "import app_plan\nfrom app.repository import list_files\n\n\n"
                "def test_plan():\n    app_plan.run(list_files)\n"
            ),
        },
    )
    assert guard.scan(root) == {}


@pytest.mark.unit
def test_private_helper_is_not_a_site(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            QUERIES: "from sqlalchemy import select\n\n\ndef _helper(db):\n    return db.execute(select(1))\n"
        },
    )
    assert guard.scan(root) == {}


@pytest.mark.unit
def test_public_method_and_sql_constant_are_sites(tmp_path: Path) -> None:
    src = (
        'LIST_SQL = "SELECT id FROM media_file"\n\n\n'
        "class Repo:\n    def find(self, db, i):\n        return db.query(i).all()\n\n"
        "    def _p(self, db):\n        return db.query(1)\n\n"
        "    def pure(self):\n        return 1\n"
    )
    root = _tree(tmp_path, {QUERIES: src})
    assert guard.scan(root) == {QUERIES: 2}


@pytest.mark.unit
def test_prose_docstring_and_non_sql_function_are_not_sites(tmp_path: Path) -> None:
    src = 'def f(x):\n    """SELECT the best WITH care."""\n    return x.get("k")\n'
    root = _tree(tmp_path, {QUERIES: src})
    assert guard.scan(root) == {}


@pytest.mark.unit
def test_modules_outside_the_layer_are_not_scanned(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "backend/app/services/plain.py": REPO_FN,
            "backend/app/models/m.py": REPO_FN,
            "backend/app/db/schema_detect/x.py": REPO_FN,
            "backend/app/db/base.py": REPO_FN,
        },
    )
    assert guard.scan(root) == {"backend/app/db/base.py": 1}


@pytest.mark.unit
def test_growth_fails_and_coverage_gain_is_loosened_until_tightened(tmp_path: Path) -> None:
    root = _tree(tmp_path, {QUERIES: REPO_FN})
    baseline = tmp_path / "b.txt"
    assert _run(root, baseline, "--write-baseline", "--reason", "uncovered at landing") == 0
    assert _run(root, baseline) == 0

    _tree(root, {"backend/tests/unit/test_plan.py": PLAN_TEST})
    assert _run(root, baseline) == 1  # coverage rose: baseline loosened
    assert _run(root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8") == ""

    (root / "backend/tests/unit/test_plan.py").unlink()
    assert _run(root, baseline) == 1  # new uncovered site


@pytest.mark.unit
def test_unparseable_file_fails_closed(tmp_path: Path) -> None:
    root = _tree(tmp_path, {QUERIES: "def (:\n"})
    assert _run(root, tmp_path / "b.txt") == 2


@pytest.mark.unit
def test_real_repo_matches_committed_baseline() -> None:
    start = time.process_time()
    assert guard.main(["--root", str(_REPO)]) == 0
    # Measured 2026-12-12 on a loaded host: 1.35-1.4 s CPU, was 4.1-5.1 s before the lazy re-export
    # parse. 3 s leaves 2x headroom and still fails on a return to parsing every app module.
    assert time.process_time() - start < 3
