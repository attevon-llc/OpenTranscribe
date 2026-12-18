"""``build.sh``: builds a clean paper, refuses a leftover todo marker and an undefined reference."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_BUILD = Path(__file__).resolve().parents[4] / "scripts" / "bench" / "paper_bench" / "build.sh"
_TEX = Path("/usr/local/texlive/2026/bin/x86_64-linux/latexmk")
_DOC = "\\documentclass{article}\n\\begin{document}\n%s\n\\end{document}\n"


def _build(directory: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(_BUILD), "--skip-analysis", "--dir", str(directory)],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_a_leftover_todo_stops_the_build_before_latex_runs(tmp_path: Path):
    (tmp_path / "paper.tex").write_text(_DOC % "\\todo{write this}")
    result = _build(tmp_path)
    assert result.returncode == 1
    assert "unresolved" in result.stderr and "paper.tex" in result.stderr


def test_a_missing_main_file_is_an_error(tmp_path: Path):
    result = _build(tmp_path)
    assert result.returncode == 1 and "no main .tex" in result.stderr


def test_unknown_arguments_are_a_usage_error():
    result = subprocess.run(
        ["bash", str(_BUILD), "--nope"], capture_output=True, text=True, timeout=30, check=False
    )
    assert result.returncode == 2


@pytest.mark.skipif(
    not _TEX.exists() or shutil.which("bash") is None, reason="TeX Live not installed"
)
def test_a_clean_paper_builds_a_pdf_and_an_undefined_reference_fails(tmp_path: Path):
    (tmp_path / "paper.tex").write_text(_DOC % "Hello \\ref{sec:x}.\\label{sec:x}")
    ok = _build(tmp_path)
    assert ok.returncode == 0, ok.stderr
    assert (tmp_path / "paper.pdf").read_bytes().startswith(b"%PDF")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "paper.tex").write_text(_DOC % "See \\ref{sec:missing}.")
    failed = _build(bad)
    assert failed.returncode == 1 and "undefined" in (failed.stdout + failed.stderr)
