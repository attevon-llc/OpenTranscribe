"""Tests for ``scripts/guards/check_api_boundary.py`` (framework details leaking across layers)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.support._guard_harness import REPO
from tests.unit.support._guard_harness import load_guard
from tests.unit.support._guard_harness import make_tree
from tests.unit.support._guard_harness import record_baseline
from tests.unit.support._guard_harness import run_guard

guard = load_guard("check_api_boundary")

PROBE = (
    "from fastapi import HTTPException\n\n\ndef f():\n    raise HTTPException(status_code=400)\n"
)
ORM = "def f(db):\n    return db.query(1).all()\n"


@pytest.mark.unit
def test_clean_tree_passes_with_empty_baseline(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/ok.py": "x = 1\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 0


@pytest.mark.unit
def test_planted_import_and_raise_outside_api_fail(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/_probe.py": PROBE})
    counts = guard.scan(root)
    assert counts == {
        "fastapi_import::backend/app/services/_probe.py": 1,
        "http_exception_raise::backend/app/services/_probe.py": 1,
    }
    assert run_guard(guard, root, tmp_path / "b.txt") == 1


@pytest.mark.unit
def test_lazy_import_and_bare_raise_are_counted(tmp_path: Path) -> None:
    src = "def f():\n    import starlette.requests\n    raise HTTPException\n"
    counts = guard.count_source(src, "backend/app/services/x.py")
    assert counts["fastapi_import"] == 1
    assert counts["http_exception_raise"] == 1


@pytest.mark.unit
def test_orm_call_is_left_to_the_sql_layer_guard(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/api/endpoints/x.py": ORM})
    assert guard.scan(root) == {}


@pytest.mark.unit
def test_http_layer_is_not_counted(tmp_path: Path) -> None:
    root = make_tree(
        tmp_path,
        {
            "backend/app/api/endpoints/x.py": PROBE,
            "backend/app/middleware/m.py": PROBE,
            "backend/app/startup/s.py": PROBE,
            "backend/app/main.py": PROBE,
        },
    )
    assert guard.scan(root) == {}


@pytest.mark.unit
def test_growth_fails_and_shrink_is_loosened_until_tightened(tmp_path: Path) -> None:
    root = make_tree(
        tmp_path, {"backend/app/services/a.py": PROBE + "\n" + PROBE.replace("f(", "g(")}
    )
    baseline = tmp_path / "b.txt"
    record_baseline(guard, root, baseline, "layering: removal planned")
    assert run_guard(guard, root, baseline) == 0

    (root / "backend/app/services/a.py").write_text(PROBE, encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1  # loosened baseline
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8").split("\t")[1] == "1"

    (root / "backend/app/services/a.py").write_text(
        PROBE + PROBE.replace("f(", "g("), encoding="utf-8"
    )
    assert run_guard(guard, root, baseline) == 1  # grew past baseline


@pytest.mark.unit
def test_stale_entry_fails_and_tighten_removes_it(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/_probe.py": PROBE})
    baseline = tmp_path / "b.txt"
    record_baseline(guard, root, baseline, "layering: removal planned")
    (root / "backend/app/services/_probe.py").write_text("x = 1\n", encoding="utf-8")
    assert run_guard(guard, root, baseline) == 1
    assert run_guard(guard, root, baseline, "--tighten") == 0
    assert baseline.read_text(encoding="utf-8") == ""


@pytest.mark.unit
def test_unparseable_file_fails_closed(tmp_path: Path) -> None:
    root = make_tree(tmp_path, {"backend/app/services/broken.py": "def (:\n"})
    assert run_guard(guard, root, tmp_path / "b.txt") == 2


@pytest.mark.unit
def test_real_repo_passes_with_committed_baseline() -> None:
    assert guard.main(["--root", str(REPO)]) == 0


@pytest.mark.unit
def test_empty_reports_the_baselined_finding_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, {"backend/app/services/_probe.py": PROBE})
    baseline = tmp_path / "b.txt"
    record_baseline(guard, root, baseline, "layering: removal planned")
    before = baseline.read_text(encoding="utf-8")
    assert run_guard(guard, root, baseline) == 0
    capsys.readouterr()
    assert run_guard(guard, root, baseline, "--empty") == 1
    captured = capsys.readouterr()
    assert "new violation" in captured.out + captured.err
    assert baseline.read_text(encoding="utf-8") == before
