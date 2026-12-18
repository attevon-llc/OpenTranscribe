"""Shared scaffolding for the tests of the tool-wrapping ratchet guards in ``scripts/guards/``.

Each guard wraps an external linter. The tests put a fake linter on PATH that prints canned output in
the tool's format inside a throwaway git repo, so they need neither the real tool nor its runtime.
A guard's test module subclasses ``RatchetSuite`` (the base is not collected: its name does not start
with ``Test``) and fills in the class attributes that describe the tool; every subclass then runs the
same ratchet scenarios: new finding fails, baselined passes, stale baseline needs ``--tighten``, wrong
version or missing tool is an error, ``--empty`` reports and writes nothing.
"""

from __future__ import annotations

import importlib.util
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

GUARDS_DIR = Path(__file__).resolve().parents[4] / "scripts" / "guards"


def load_guard(script: str) -> ModuleType:
    """Import ``scripts/guards/<script>`` as a module under a private name."""
    spec = importlib.util.spec_from_file_location(f"_{script[:-3]}_under_test", GUARDS_DIR / script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def git_tree(root: Path, files: dict[str, str]) -> Path:
    """Write ``files`` (path -> text) under ``root`` and ``git add`` them, so ``git ls-files`` sees them."""
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True, capture_output=True)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    return root


def target_tree(root: Path, targets: Any, files: dict[str, str] | None = None) -> Path:
    """Create each ``targets`` directory under ``root``, then write ``files`` (path -> text)."""
    for target in targets:
        (root / target).mkdir(parents=True, exist_ok=True)
    for rel, body in (files or {}).items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return root


def run_script(script: Path, root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    """Run a repo script with this interpreter against the tree at ``root`` (``--root``)."""
    return subprocess.run(
        [sys.executable, str(script), "--root", str(root), *extra],
        capture_output=True,
        text=True,
        check=False,
    )


class RatchetSuite:
    """Scenarios every tool-wrapping ratchet guard must pass; subclasses describe the tool."""

    guard: Any
    tool: str  # binary name the guard runs
    version_flag: str  # argument the guard passes to read the tool version
    version_line: str  # what the fake prints for it, with a ``{version}`` placeholder
    reason: str  # reason text for ``--write-baseline``
    files: dict[str, str]  # path -> content planted in the throwaway repo
    first_key: str  # baseline key of ``FIRST`` as the guard reports it

    FIRST: Any  # one finding, as ``render`` accepts it
    SECOND: Any  # a finding of another rule

    def render(self, findings: list) -> str:
        """Tool output for ``findings`` in the format the guard parses."""
        raise NotImplementedError

    def fake_tool(self, directory: Path, findings: list, version: str) -> None:
        script = directory / self.tool
        script.write_text(
            "#!/bin/bash\n"
            f'if [[ "$1" == "{self.version_flag}" ]]; then echo "{self.version_line.format(version=version)}"; exit 0; fi\n'
            f"cat <<'OUT'\n{self.render(findings)}\nOUT\n"
            f"exit {1 if findings else 0}\n",
            encoding="utf-8",
        )
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def repo(self, tmp_path: Path, findings: list, version: str | None = None) -> Path:
        root = tmp_path / "repo"
        for name, content in self.files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(content, encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
        (tmp_path / "bin").mkdir()
        self.fake_tool(tmp_path / "bin", findings, version or self.guard.PINNED)
        return root

    def run(self, root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *extra: str) -> int:
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:/usr/bin:/bin")
        code: int = self.guard.main(
            ["--root", str(root), "--baseline", str(root / "b.txt"), *extra]
        )
        return code

    def baseline_first(self, tmp_path, monkeypatch) -> Path:
        """A repo with ``FIRST`` found and recorded in the baseline."""
        root = self.repo(tmp_path, [self.FIRST])
        assert (
            self.run(root, monkeypatch, tmp_path, "--write-baseline", "--reason", self.reason) == 0
        )
        return root

    def test_new_finding_fails_and_names_file_and_rule(self, tmp_path, monkeypatch, capsys):
        root = self.repo(tmp_path, [self.FIRST])
        assert self.run(root, monkeypatch, tmp_path) == 1
        assert self.first_key in capsys.readouterr().err

    def test_clean_tree_passes(self, tmp_path, monkeypatch):
        root = self.repo(tmp_path, [])
        assert self.run(root, monkeypatch, tmp_path) == 0

    def test_baselined_finding_passes_and_a_second_one_fails(self, tmp_path, monkeypatch):
        root = self.baseline_first(tmp_path, monkeypatch)
        assert self.run(root, monkeypatch, tmp_path) == 0
        self.fake_tool(tmp_path / "bin", [self.FIRST, self.FIRST], self.guard.PINNED)
        assert self.run(root, monkeypatch, tmp_path) == 1

    def test_stale_baseline_line_fails_and_tighten_repairs_it(self, tmp_path, monkeypatch):
        root = self.baseline_first(tmp_path, monkeypatch)
        self.fake_tool(tmp_path / "bin", [], self.guard.PINNED)
        assert self.run(root, monkeypatch, tmp_path) == 1
        assert self.run(root, monkeypatch, tmp_path, "--tighten") == 0
        assert self.run(root, monkeypatch, tmp_path) == 0

    def test_wrong_version_is_an_error_not_a_pass(self, tmp_path, monkeypatch):
        root = self.repo(tmp_path, [], version="0.0.1")
        assert self.run(root, monkeypatch, tmp_path) == 2

    def test_missing_tool_exits_2(self, tmp_path, monkeypatch):
        root = self.repo(tmp_path, [])
        (tmp_path / "bin" / self.tool).unlink()
        assert self.run(root, monkeypatch, tmp_path) == 2

    def test_empty_reports_the_baselined_finding_and_writes_nothing(
        self, tmp_path, monkeypatch, capsys
    ):
        root = self.baseline_first(tmp_path, monkeypatch)
        before = (root / "b.txt").read_text(encoding="utf-8")
        assert self.run(root, monkeypatch, tmp_path) == 0
        capsys.readouterr()
        assert self.run(root, monkeypatch, tmp_path, "--empty") == 1
        assert self.first_key in capsys.readouterr().err
        assert (root / "b.txt").read_text(encoding="utf-8") == before
