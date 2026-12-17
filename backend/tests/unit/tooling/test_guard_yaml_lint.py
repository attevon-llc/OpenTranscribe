"""Tests for ``scripts/guards/check_yaml_lint.py`` (the yamllint ratchet).

A fake ``yamllint`` on PATH prints canned output in the tool's format inside a throwaway git repo, so
the tests need not the real tool.
"""

from __future__ import annotations

import importlib.util
import stat
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "guards" / "check_yaml_lint.py"
REASON = "the yamllint ratchet written before it was linted"


def _load():
    spec = importlib.util.spec_from_file_location("_check_yaml_lint_under_test", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


guard = _load()

A = 'ci/a.yml:1:1: [warning] missing document start "---" (document-start)'
B = "ci/a.yml:4:3: [error] too many spaces after colon (colons)"


def _render(findings: list[str]) -> str:
    return "\n".join(findings)


def _fake_tool(directory: Path, findings: list[str], version: str) -> None:
    script = directory / "yamllint"
    script.write_text(
        "#!/bin/bash\n"
        f'if [[ "$1" == "--version" ]]; then echo "yamllint {version}"; exit 0; fi\n'
        f"cat <<'OUT'\n{_render(findings)}\nOUT\n"
        f"exit {1 if findings else 0}\n",
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)


def _repo(tmp_path: Path, findings: list[str], version: str | None = None) -> Path:
    root = tmp_path / "repo"
    (root / "scripts" / "guards" / "config").mkdir(parents=True)
    (root / "ci").mkdir(parents=True, exist_ok=True)
    (root / "ci/a.yml").write_text("x\n", encoding="utf-8")
    (root / "scripts/guards/config/yamllint.yaml").write_text("\n", encoding="utf-8")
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
    assert guard.parse(_render([A, A, B])) == {
        "ci/a.yml::document-start": 2,
        "ci/a.yml::colons": 1,
    }


def test_planted_finding_fails_and_names_file_and_rule(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [A])
    assert _run(root, monkeypatch, tmp_path) == 1
    assert "ci/a.yml::document-start" in capsys.readouterr().err


def test_clean_tree_passes(tmp_path, monkeypatch):
    root = _repo(tmp_path, [])
    assert _run(root, monkeypatch, tmp_path) == 0


def test_baselined_finding_passes_and_a_second_one_fails(tmp_path, monkeypatch):
    root = _repo(tmp_path, [A])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    assert _run(root, monkeypatch, tmp_path) == 0
    _fake_tool(tmp_path / "bin", [A, A], guard.PINNED)
    assert _run(root, monkeypatch, tmp_path) == 1


def test_stale_baseline_line_fails_and_tighten_repairs_it(tmp_path, monkeypatch):
    root = _repo(tmp_path, [A])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    _fake_tool(tmp_path / "bin", [], guard.PINNED)
    assert _run(root, monkeypatch, tmp_path) == 1
    assert _run(root, monkeypatch, tmp_path, "--tighten") == 0
    assert _run(root, monkeypatch, tmp_path) == 0


def test_wrong_version_is_an_error_not_a_pass(tmp_path, monkeypatch):
    root = _repo(tmp_path, [], version="0.0.1")
    assert _run(root, monkeypatch, tmp_path) == 2


def test_missing_tool_exits_2(tmp_path, monkeypatch):
    root = _repo(tmp_path, [])
    (tmp_path / "bin" / "yamllint").unlink()
    assert _run(root, monkeypatch, tmp_path) == 2


def test_empty_reports_the_baselined_finding_and_writes_nothing(tmp_path, monkeypatch, capsys):
    root = _repo(tmp_path, [A])
    assert _run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", REASON) == 0
    before = (root / "b.txt").read_text(encoding="utf-8")
    assert _run(root, monkeypatch, tmp_path) == 0
    capsys.readouterr()
    assert _run(root, monkeypatch, tmp_path, "--empty") == 1
    assert "ci/a.yml::document-start" in capsys.readouterr().err
    assert (root / "b.txt").read_text(encoding="utf-8") == before
