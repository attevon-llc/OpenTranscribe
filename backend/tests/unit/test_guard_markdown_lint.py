"""Tests for ``scripts/guards/check_markdown_lint.py`` (the markdownlint ratchet).

A fake ``markdownlint-cli2`` on PATH prints canned findings in the tool's text format, inside a
throwaway git repo, so the tests need neither node nor the real tool.
"""

from __future__ import annotations

import importlib.util
import stat
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "guards" / "check_markdown_lint.py"
REASON = "markdown written before it was linted"


def _load():
    spec = importlib.util.spec_from_file_location("_check_markdown_lint_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()

FENCE = 'docs/a.md:3 error MD040/fenced-code-language Fenced code blocks should have a language [Context: "```"]'
TABLE = "docs/a.md:9:1 error MD056/table-column-count Table column count [Expected: 2; Actual: 3]"


def _fake_tool(directory: Path, findings: list[str], version: str) -> None:
    body = "\n".join(findings)
    script = directory / "markdownlint-cli2"
    script.write_text(
        "#!/bin/bash\n"
        f'if [[ "$1" == "--help" ]]; then echo "markdownlint-cli2 v{version} (markdownlint v1)"; exit 0; fi\n'
        f"cat <<'OUT'\n{body}\nOUT\n"
        f"exit {1 if findings else 0}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _repo(tmp_path: Path, findings: list[str], version: str | None = None) -> Path:
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.md").write_text("# A\n", encoding="utf-8")
    (root / ".markdownlint-cli2.jsonc").write_text("{}\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    (tmp_path / "bin").mkdir()
    _fake_tool(tmp_path / "bin", findings, version or guard.PINNED)
    return root


def _run(root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *extra: str) -> int:
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
    code: int = guard.main(["--root", str(root), "--baseline", str(root / "b.txt"), *extra])
    return code


def test_parse_counts_findings_per_file_and_rule() -> None:
    assert guard.parse("\n".join([FENCE, FENCE, TABLE, "Summary: 3 error(s)"])) == {
        "docs/a.md::MD040": 2,
        "docs/a.md::MD056": 1,
    }


def test_new_finding_fails_against_an_empty_baseline(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [FENCE])
    assert _run(root, monkeypatch, tmp_path) == 1
    assert "docs/a.md::MD040" in capsys.readouterr().err


def test_baselined_finding_passes_and_a_second_one_fails(tmp_path, monkeypatch):
    root = _repo(tmp_path, [FENCE])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    assert _run(root, monkeypatch, tmp_path) == 0
    _fake_tool(tmp_path / "bin", [FENCE, FENCE], guard.PINNED)
    assert _run(root, monkeypatch, tmp_path) == 1


def test_fixed_finding_is_stale_until_tightened(tmp_path, monkeypatch):
    root = _repo(tmp_path, [FENCE])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    _fake_tool(tmp_path / "bin", [], guard.PINNED)
    assert _run(root, monkeypatch, tmp_path) == 1
    assert _run(root, monkeypatch, tmp_path, "--tighten") == 0


def test_wrong_version_and_missing_tool_are_errors_not_passes(tmp_path, monkeypatch):
    root = _repo(tmp_path, [], version="0.0.1")
    assert _run(root, monkeypatch, tmp_path) == 2
    (tmp_path / "bin" / "markdownlint-cli2").unlink()
    assert _run(root, monkeypatch, tmp_path) == 2


def test_failure_with_unreadable_output_is_an_error(tmp_path, monkeypatch):
    root = _repo(tmp_path, ["something went wrong"])
    assert _run(root, monkeypatch, tmp_path) == 2


def test_empty_reports_the_baselined_finding_and_writes_nothing(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [FENCE])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    before = (root / "b.txt").read_text(encoding="utf-8")
    assert _run(root, monkeypatch, tmp_path) == 0
    capsys.readouterr()
    assert _run(root, monkeypatch, tmp_path, "--empty") == 1
    assert "docs/a.md::MD040" in capsys.readouterr().err
    assert (root / "b.txt").read_text(encoding="utf-8") == before
