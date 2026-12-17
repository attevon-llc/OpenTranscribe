"""Tests for ``scripts/guards/check_gitleaks_tree.py`` with a stub gitleaks binary.

The stub stands in for gitleaks so the plumbing is tested without the pinned binary: it records
its arguments and the files it was shown, and writes a JSON report the test controls. The real
scan (pinned gitleaks over this repository) is the ``gitleaks-tree`` pre-push hook itself.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from _guard_harness import load_guard

pytestmark = pytest.mark.unit

guard = load_guard("check_gitleaks_tree.py")

STUB = """#!{python}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
Path(os.environ["STUB_ARGS"]).write_text(json.dumps(args))
seen = sorted(str(p) for p in Path(".").rglob("*") if p.is_file())
Path(os.environ["STUB_SEEN"]).write_text(json.dumps(seen))
mode = os.environ["STUB_MODE"]
if mode == "crash":
    sys.exit(3)
rows = []
if mode == "find":
    rows = [{{"File": f, "StartLine": 7, "RuleID": "generic-api-key",
              "Secret": "SHOULD-NOT-PRINT", "Match": "key = SHOULD-NOT-PRINT"}} for f in seen]
Path(args[args.index("--report-path") + 1]).write_text(json.dumps(rows))
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repository with one tracked file and one untracked file."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    (root / "tracked.py").write_text("x = 1\n", encoding="utf-8")
    _git(root, "add", "tracked.py")
    (root / "untracked.py").write_text("y = 2\n", encoding="utf-8")
    return root


@pytest.fixture
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An executable gitleaks stand-in; its recordings land beside it."""
    path = tmp_path / "gitleaks"
    path.write_text(STUB.format(python=sys.executable), encoding="utf-8")
    path.chmod(0o755)
    monkeypatch.setenv("STUB_ARGS", str(tmp_path / "args.json"))
    monkeypatch.setenv("STUB_SEEN", str(tmp_path / "seen.json"))
    return path


def _run(repo: Path, stub: Path, mode: str, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("STUB_MODE", mode)
    code: int = guard.main(["--root", str(repo), "--gitleaks", str(stub)])
    return code


def test_clean_scan_passes_and_sees_only_tracked_files(
    repo: Path, stub: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(repo, stub, "clean", monkeypatch) == 0
    assert json.loads((stub.parent / "seen.json").read_text()) == ["tracked.py"]


def test_finding_fails_and_prints_location_never_the_value(
    repo: Path, stub: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(repo, stub, "find", monkeypatch) == 1
    out, err = capsys.readouterr()
    assert out == "tracked.py:7 generic-api-key\n"
    assert "SHOULD-NOT-PRINT" not in out + err


def test_scan_runs_redacted_over_the_export(
    repo: Path, stub: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(repo, stub, "clean", monkeypatch)
    args = json.loads((stub.parent / "args.json").read_text())
    assert args[0] == "dir"
    assert "--redact" in args
    assert args[-1] == "."


def test_gitleaks_failure_is_exit_2(
    repo: Path, stub: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _run(repo, stub, "crash", monkeypatch) == 2


def test_missing_binary_is_exit_2(repo: Path, tmp_path: Path) -> None:
    assert guard.main(["--root", str(repo), "--gitleaks", str(tmp_path / "absent")]) == 2
