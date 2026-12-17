"""Tests for ``scripts/guards/check_cited_paths.py``, each on a throwaway git tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SCRIPT = _REPO / "scripts" / "guards" / "check_cited_paths.py"
_REASON = "fixture reason: the guard is proven on a temp tree"


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _tree(root: Path, files: dict[str, str]) -> Path:
    _git(root, "init", "-q")
    files = {"scripts/guards/_baseline.py": "", "docs/guide.md": "# guide\n", **files}
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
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
        ("src/a.py", "# see docs/gone.md for the plan\n"),
        ("src/a.py", "x = 1  " + "# also docs/gone.md\n"),
        ("src/a.rs", "//! the oracle is scripts/missing.py\n"),
        ("src/a.sh", "# run scripts/missing.sh first\n"),
    ],
)
def test_a_citation_of_a_missing_file_fails(tmp_path: Path, rel: str, text: str) -> None:
    root = _tree(tmp_path, {rel: text})
    result = _run(root)
    assert result.returncode == 1, result.stdout + result.stderr
    assert rel in result.stderr
    assert "new violation" in result.stderr


@pytest.mark.unit
def test_a_citation_of_a_tracked_file_passes(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"src/a.py": "# see docs/guide.md\n"})
    result = _run(root)
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_a_citation_resolves_from_a_directory_above_the_citing_file(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {"pkg/docs/local.md": "x\n", "pkg/src/a.py": "# see docs/local.md\n"},
    )
    assert _run(root).returncode == 0


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "# see https://example.com/docs/gone.md\n",
        "# see docs/<name>.md\n",
        "# every file under docs/*.md\n",
        "# upstream/docs/gone.md lives elsewhere\n",
        "v = 'docs/gone.md'\n",
        # a `#` inside a Python string literal is not a comment (a test fixture tree)
        '{"src/b.py": "x = 1  # noqa", "docs/gone.md": "y"}\n',
    ],
)
def test_urls_placeholders_globs_and_non_comments_are_not_citations(
    tmp_path: Path, text: str
) -> None:
    root = _tree(tmp_path, {"src/a.py": text})
    assert _run(root).returncode == 0


@pytest.mark.unit
def test_roots_and_out_of_scope_come_from_guards_toml(tmp_path: Path) -> None:
    root = _tree(
        tmp_path,
        {
            "src/a.py": "# tools/run.sh and docs/archive/old.md and docs/gone.md\n",
            "scripts/guards/guards.toml": (
                '[cited_paths]\nroots = ["docs", "tools"]\nout_of_scope = ["docs/archive/"]\n'
            ),
        },
    )
    result = _run(root, "--empty")
    assert result.returncode == 1
    assert "src/a.py: 2 missing citation(s)" in result.stderr


@pytest.mark.unit
def test_a_baselined_finding_passes_and_a_new_one_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path, {"src/a.py": "# docs/gone.md\n"})
    assert _run(root, "--write-baseline", "--reason", _REASON).returncode == 0
    assert _run(root).returncode == 0
    (root / "src/a.py").write_text("# docs/gone.md and docs/gone2.md\n", encoding="utf-8")
    result = _run(root)
    assert result.returncode == 1
    assert "src/a.py" in result.stderr


@pytest.mark.unit
def test_outside_a_git_repository_is_an_error_not_a_pass(tmp_path: Path) -> None:
    (tmp_path / "scripts/guards").mkdir(parents=True)
    (tmp_path / "scripts/guards/_baseline.py").write_text("", encoding="utf-8")
    result = _run(tmp_path)
    assert result.returncode == 2
    assert "git ls-files failed" in result.stderr
