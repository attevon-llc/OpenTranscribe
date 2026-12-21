"""Tests for ``scripts/guards/check_test_skips.py``, each on a throwaway git tree."""

from __future__ import annotations

import ast
import importlib
import os
import subprocess
import sys
from collections.abc import Callable
from collections.abc import Iterator
from collections.abc import Sequence
from pathlib import Path

import pytest

from tests.unit.tooling._guard_harness import load_guard

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_test_skips.py"
check_test_skips = load_guard("check_test_skips.py")
# The guard puts its own folder on the path, so this is the module it calls the pool through.
_ast_scan = importlib.import_module("_ast_scan")  # the copy the guard imported

# Built from pieces so this file carries no skip site of its own.
_PY_SKIP = "import pytest\ndef test_a():\n    pytest." + "skip()\n"
_RS_SKIP = "#[" + "ignore]\n#[test]\nfn t() {}\n"
_TS_SKIP = "it." + "skip('x', () => {});\n"
_CLEAN = "def test_a():\n    assert 1\n"
_REASON = "fixture reason: the guard is proven on a temp tree"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _tree(root: Path, files: dict[str, str]) -> Path:
    _git(root, "init", "-q")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "scripts/guards").mkdir(parents=True, exist_ok=True)
    (root / "scripts/guards/_baseline.py").write_text("", encoding="utf-8")
    _git(root, "add", "-A")
    return root


def _run(root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("rel", "text"),
    [
        ("backend/tests/test_a.py", _PY_SKIP),
        (
            "backend/tests/test_a.py",
            "import pytest\n@pytest.mark." + "xfail\ndef test_a():\n    assert 1\n",
        ),
        ("backend/tests/test_a.py", "import pytest\nx = pytest." + "importorskip('y')\n"),
        ("engine/crates/c/tests/t.rs", _RS_SKIP),
        ("frontend/src/a.test.ts", _TS_SKIP),
        ("frontend/src/a.test.ts", "it." + "todo('later');\n"),
    ],
)
def test_a_new_skip_site_fails_against_an_empty_baseline(
    tmp_path: Path, rel: str, text: str
) -> None:
    root = _tree(tmp_path, {rel: text})
    result = _run(root)
    assert result.returncode == 1, result.stdout + result.stderr
    assert rel in result.stderr
    assert "new violation" in result.stderr


@pytest.mark.unit
def test_a_clean_tree_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _CLEAN})
    assert _run(root).returncode == 0


@pytest.mark.unit
def test_a_recorded_skip_passes_and_a_second_one_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    assert _run(root).returncode == 0
    (root / "backend/tests/test_a.py").write_text(_PY_SKIP + _PY_SKIP, encoding="utf-8")
    result = _run(root)
    assert result.returncode == 1
    assert "grew past the baseline" in result.stderr


@pytest.mark.unit
def test_empty_ignores_the_baseline(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    assert _run(root, "--empty").returncode == 1


@pytest.mark.unit
def test_a_removed_skip_must_lower_the_baseline(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    (root / "backend/tests/test_a.py").write_text(_CLEAN, encoding="utf-8")
    result = _run(root, "--tighten")
    assert result.returncode == 0, result.stderr
    assert _run(root).returncode == 0


@pytest.mark.unit
def test_not_a_git_tree_exits_two(tmp_path: Path) -> None:
    (tmp_path / "scripts/guards").mkdir(parents=True)
    (tmp_path / "scripts/guards/_baseline.py").write_text("", encoding="utf-8")
    result = _run(tmp_path)
    assert result.returncode == 2, result.stderr


_CLEAN_SITES = [
    pytest.param(
        "import pytest\n@pytest.mark.skipif(\n    sys.platform == 'win32',\n"
        "    reason='posix only',\n)\ndef test_a():\n    assert 1\n",
        id="multi-line-skipif-with-reason",
    ),
    pytest.param(
        "import pytest\nx = pytest.importorskip('y', reason='optional')\n", id="importorskip-reason"
    ),
    pytest.param(
        "import pytest\ndef test_a():\n    pytest.skip('needs a GPU')\n", id="skip-with-reason"
    ),
    pytest.param(
        "# pytest.skip() is mentioned here\ns = 'pytest.skip()'\n", id="comment-and-string"
    ),
]


@pytest.mark.unit
@pytest.mark.parametrize("text", _CLEAN_SITES)
def test_a_skip_with_a_reason_or_a_comment_about_one_is_clean(tmp_path: Path, text: str) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": text})
    result = _run(root)
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "import pytest\nx = pytest.importorskip('y', reason='')\n",
        "import pytest\n@pytest.mark.skipif(\n    cond,\n)\ndef test_a():\n    assert 1\n",
        "import pytest\n@pytest.mark.skip(reason='later')\ndef test_a():\n    assert 1\n",
        "import pytest\n@pytest.mark.xfail(strict=True, reason='bug')\ndef test_a():\n    assert 1\n",
    ],
)
def test_a_reasonless_conditional_skip_an_unconditional_skip_and_an_xfail_fail(
    tmp_path: Path, text: str
) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": text})
    assert _run(root).returncode == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    ("rel", "text", "clean"),
    [
        ("engine/crates/c/tests/t.rs", '#[ignore = "needs a GPU"]\nfn t() {}\n', True),
        ("engine/crates/c/tests/t.rs", "// #[ignore] in a comment\nfn t() {}\n", True),
        ("frontend/src/a.test.ts", "it.skip('x', () => {}); // blocked on an upstream fix\n", True),
        ("frontend/src/a.test.ts", "// it.skip('x') was removed\n", True),
        ("frontend/src/a.test.ts", "it.skipIf(cond)('x', () => {});\n", False),
    ],
)
def test_rust_and_frontend_sites_follow_the_reason_rule(
    tmp_path: Path, rel: str, text: str, clean: bool
) -> None:
    root = _tree(tmp_path, {rel: text})
    assert (_run(root).returncode == 0) is clean


@pytest.mark.unit
def test_selftest_and_report_run() -> None:
    selftest = subprocess.run(
        [sys.executable, str(_SCRIPT), "--selftest"], capture_output=True, text=True, check=False
    )
    assert selftest.returncode == 0, selftest.stderr


@pytest.mark.unit
def test_report_counts_per_class_and_file(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"backend/tests/test_a.py": _PY_SKIP})
    result = _run(root, "--report")
    assert result.returncode == 0
    assert "skip\t1" in result.stdout
    assert "backend/tests/test_a.py\t1" in result.stdout


@pytest.mark.unit
def test_a_file_that_names_no_skip_is_parsed_but_not_walked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    walked: list[ast.AST] = []
    real_walk = ast.walk

    def walk(node: ast.AST) -> Iterator[ast.AST]:
        walked.append(node)
        return real_walk(node)

    monkeypatch.setattr(ast, "walk", walk)
    assert check_test_skips.classify("t/test_a.py", _CLEAN) == []
    assert walked == []


@pytest.mark.unit
def test_an_unparsable_file_that_names_no_skip_is_still_an_error() -> None:
    with pytest.raises(check_test_skips.bl.ScanError):
        check_test_skips.classify("t/test_a.py", "def (:\n")


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "import pytest\npytestmark = pytest.mark." + "skip\n",
        "import unittest\n@unittest.expected" + "Failure\ndef test_a():\n    pass\n",
        # Python normalises identifiers (NFKC), so a full-width letter still names ``skip``.
        "import pytest\ndef test_a():\n    pytest.\uff53kip()\n",
    ],
    ids=["bare-mark-attribute", "bare-expected-failure", "full-width-identifier"],
)
def test_a_site_the_text_filter_must_not_lose(text: str) -> None:
    assert len(check_test_skips.classify("t/test_a.py", text)) == 1


@pytest.mark.unit
def test_files_are_scanned_through_the_pool_and_match_a_serial_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = {f"t/test_{i}.py": (_PY_SKIP if i % 3 == 0 else _CLEAN) for i in range(40)}
    root = _tree(tmp_path, files)
    submitted: list[str] = []
    real_map = _ast_scan.map_files

    def recording[Item, Result](
        fn: Callable[[Item], Result],
        items: Sequence[Item],
        *,
        initializer: Callable[[], None] | None = None,
    ) -> list[Result]:
        submitted.append(getattr(fn, "__name__", ""))
        results: list[Result] = real_map(fn, items, initializer=initializer)
        return results

    monkeypatch.setattr(_ast_scan, "map_files", recording)
    monkeypatch.setenv("OT_AUDIT_WORKERS", "4")
    parallel = check_test_skips.findings_by_file(root)
    monkeypatch.setenv("OT_AUDIT_WORKERS", "1")
    serial = check_test_skips.findings_by_file(root)
    assert submitted == ["_file_findings", "_file_findings"]
    assert parallel == serial
    assert len(parallel) == 14


@pytest.mark.unit
def test_the_pool_and_a_serial_run_report_the_same_parse_error(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"t/test_a.py": _CLEAN, "t/test_b.py": "def (:\n"})
    runs = [
        subprocess.run(
            [sys.executable, str(_SCRIPT), "--root", str(root)],
            env={**os.environ, "OT_AUDIT_WORKERS": workers},
            capture_output=True,
            text=True,
            check=False,
        )
        for workers in ("1", "4")
    ]
    assert [r.returncode for r in runs] == [2, 2]
    assert runs[0].stderr == runs[1].stderr
