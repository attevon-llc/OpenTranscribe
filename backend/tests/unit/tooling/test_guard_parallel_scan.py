"""The whole-tree AST guards scan over a process pool, and give the serial run's exact output.

Each guard's per-file function must reach the shared pool helper (``_ast_scan.map_files``), and
on a tree with planted violations ``OT_AUDIT_WORKERS=1`` and ``4`` must print the same text and
exit with the same code.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from collections.abc import Callable
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._guard_harness import GUARDS_DIR
from tests.unit.tooling._guard_harness import git_tree
from tests.unit.tooling._guard_harness import load_guard

# The two audit scripts import their siblings relative to their own folder.
sys.path.insert(0, str(GUARDS_DIR))


@dataclass(frozen=True)
class _Case:
    """One guard: what to plant, how to run it, which functions it hands to the pool."""

    script: str
    files: dict[str, str]
    argv: Callable[[Path], list[str]]
    pooled: tuple[str, ...]


def _planted(folder: str, source: str) -> dict[str, str]:
    """Three files that violate the rule and three that do not."""
    dirty = {f"{folder}/dirty_{i}.py": source for i in range(3)}
    clean = {f"{folder}/clean_{i}.py": "VALUE = 1\n" for i in range(3)}
    return {**dirty, **clean}


def _ratchet_argv(root: Path) -> list[str]:
    return ["--root", str(root), "--baseline", str(root / "baseline.txt")]


_CASES = [
    _Case(
        "audit-session-lifetime.py",
        _planted(
            "app",
            "def f():\n    with session_scope() as db:\n        subprocess.run(['ffmpeg'])\n",
        ),
        lambda root: [str(root / "app"), "--list"],
        ("_scan_one",),
    ),
    _Case(
        "audit-error-disclosure.py",
        _planted("app/api/endpoints", "def f(m):\n    return {'error': m.last_error_message}\n"),
        lambda root: [str(root / "app")],
        ("_scan_one",),
    ),
    _Case(
        "check_query_bounds.py",
        _planted(
            "backend/app",
            "from sqlalchemy import select\n\n\ndef f(db, m):\n"
            "    return db.execute(select(m).limit(5)).scalars().all()\n",
        ),
        _ratchet_argv,
        ("_file_counts",),
    ),
    _Case(
        "check_raw_env.py",
        _planted("backend/app", "import os\n\nX = os.getenv('A')\n"),
        _ratchet_argv,
        ("_file_sites",),
    ),
    _Case(
        "check_sql_layer.py",
        _planted(
            "backend/app", "from sqlalchemy import select\n\n\ndef f(m):\n    return select(m)\n"
        ),
        _ratchet_argv,
        ("_file_counts",),
    ),
    _Case(
        "check_api_boundary.py",
        _planted("backend/app", "import fastapi\n"),
        _ratchet_argv,
        ("_file_counts",),
    ),
    _Case(
        "check_status_writes.py",
        _planted("backend/app", "def f(row):\n    row.status = 'done'\n"),
        _ratchet_argv,
        ("_file_writes",),
    ),
    _Case(
        "check_plan_coverage.py",
        {
            **{
                f"backend/app/db/dirty_{i}.py": "def rows(db):\n    return db.execute('SELECT 1')\n"
                for i in range(3)
            },
            "backend/tests/test_a.py": "def test_a():\n    assert 1\n",
            "backend/tests/test_b.py": "import app_plan\n",
        },
        _ratchet_argv,
        ("_layer_sites", "_plan_test_refs"),
    ),
    _Case(
        "check_process_ids.py",
        # Split so this file carries no planning id of its own.
        _planted("backend/app", "# left over from wave " + str(3) + "\n"),
        _ratchet_argv,
        ("_file_hits",),
    ),
]


def _run(
    case: _Case, root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str, str, list[str]]:
    guard = load_guard(case.script)
    pool_helper = importlib.import_module("_ast_scan")
    submitted: list[str] = []

    class RecordingPool(ProcessPoolExecutor):
        def map(self, fn: Any, *iterables: Any, **kwargs: Any) -> Any:
            submitted.append(fn.__name__)
            return super().map(fn, *iterables, **kwargs)

    monkeypatch.setattr(pool_helper, "ProcessPoolExecutor", RecordingPool)
    argv = case.argv(root)
    monkeypatch.setattr(sys, "argv", [case.script, *argv])
    if case.script == "audit-session-lifetime.py":
        code = guard.main("audit")
    elif case.script == "audit-error-disclosure.py":
        code = guard.main()
    else:
        code = guard.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err, submitted


@pytest.mark.unit
@pytest.mark.parametrize("case", _CASES, ids=lambda c: c.script)
def test_pooled_scan_reports_what_a_serial_scan_reports(
    case: _Case,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = git_tree(tmp_path, case.files)
    monkeypatch.setenv("OT_AUDIT_WORKERS", "1")
    serial_code, serial_out, serial_err, serial_pooled = _run(case, root, monkeypatch, capsys)
    monkeypatch.setenv("OT_AUDIT_WORKERS", "4")
    code, out, err, pooled = _run(case, root, monkeypatch, capsys)
    assert serial_code == 1
    assert "dirty_2" in serial_out + serial_err
    assert serial_pooled == []
    assert tuple(pooled) == case.pooled
    assert (code, out, err) == (serial_code, serial_out, serial_err)


#: Guards whose per-file work costs more than hashing every file does; the other two scan in full.
_CACHED_CASES = [
    case for case in _CASES if case.script not in ("check_plan_coverage.py", "check_process_ids.py")
]


@pytest.fixture
def scanned_jobs(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Serial, outside any hook or gate; records how many files each scan was handed."""
    monkeypatch.setenv("OT_AUDIT_WORKERS", "1")
    for name in ("CI", "OT_PRECOMMIT_ALL_FILES", "OT_GUARD_CACHE", "PRE_COMMIT"):
        monkeypatch.delenv(name, raising=False)
    pool_helper = importlib.import_module("_ast_scan")
    real_map = pool_helper.map_files
    scanned: list[int] = []

    def counting[Item, Result](
        fn: Callable[[Item], Result],
        items: Sequence[Item],
        *,
        initializer: Callable[[], None] | None = None,
    ) -> list[Result]:
        scanned.append(len(items))
        results: list[Result] = real_map(fn, items, initializer=initializer)
        return results

    monkeypatch.setattr(pool_helper, "map_files", counting)
    return scanned


@pytest.mark.unit
@pytest.mark.parametrize("case", _CACHED_CASES, ids=lambda c: c.script)
def test_cached_scan_reports_what_a_full_scan_reports(
    case: _Case,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    scanned_jobs: list[int],
) -> None:
    """In a commit hook an unchanged file is not scanned again, and the report does not move."""
    root = git_tree(tmp_path, case.files)
    monkeypatch.chdir(root)

    def run() -> tuple[tuple[int, str, str], int]:
        scanned_jobs.clear()
        code, out, err, _ = _run(case, root, monkeypatch, capsys)
        return (code, out, err), sum(scanned_jobs)

    full, everything = run()
    assert not (root / ".cache").exists()
    monkeypatch.setenv("PRE_COMMIT", "1")
    assert run() == (full, everything)  # cold: every file, same report
    assert run() == (full, 0)  # warm: no file, same report

    edited = next(path for path in case.files if "dirty_0" in path)
    (root / edited).write_text("VALUE = 2\n", encoding="utf-8")
    after_edit, rescanned = run()
    assert rescanned == 1
    assert "dirty_0" not in after_edit[1] + after_edit[2]
    assert "dirty_2" in after_edit[1] + after_edit[2]
    monkeypatch.setenv("CI", "true")
    assert run() == (after_edit, everything)


#: A source file is read as UTF-8 whatever the locale says (PEP 597 flags a read that is not).
_READ_WITHOUT_LOCALE = """
import pathlib, sys
sys.path.insert(0, sys.argv[1])
from session_lifetime_audit.scan import scan_file
source = pathlib.Path(sys.argv[2])
scan_file(source, source.parent)
"""


@pytest.mark.unit
def test_the_session_audit_reads_sources_as_utf8(tmp_path: Path) -> None:
    source = tmp_path / "m.py"
    source.write_text("NAME = 'caf\\u00e9'\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning", "-c"]
        + [_READ_WITHOUT_LOCALE, str(GUARDS_DIR), str(source)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
