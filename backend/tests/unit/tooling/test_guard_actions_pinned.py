"""Tests for ``scripts/guards/check_actions_pinned.py``, each on a throwaway tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "guards" / "check_actions_pinned.py"
_SHA = "a" * 40
_HEAD = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"


def _workflow(root: Path, steps: str, name: str = "ci.yml") -> None:
    path = root / ".github" / "workflows" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_HEAD + steps, encoding="utf-8")


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.unit
def test_pinned_local_and_digest_uses_pass(tmp_path: Path) -> None:
    _workflow(
        tmp_path,
        f"      - uses: actions/checkout@{_SHA}  # v4.1.0\n"
        "      - uses: ./local-action\n"
        f"      - uses: docker://alpine@sha256:{'b' * 64}\n",
    )
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.unit
def test_a_tag_pinned_uses_fails(tmp_path: Path) -> None:
    _workflow(tmp_path, "      - uses: actions/setup-node@v4\n")
    result = _run(tmp_path)
    assert result.returncode == 1
    assert "ci.yml: line 6: actions/setup-node@v4 is not pinned" in result.stderr


@pytest.mark.unit
def test_a_sha_without_a_version_comment_fails(tmp_path: Path) -> None:
    _workflow(tmp_path, f"      - uses: x/y@{_SHA}\n")
    result = _run(tmp_path)
    assert result.returncode == 1
    assert f"x/y@{_SHA} has no" in result.stderr


@pytest.mark.unit
def test_a_composite_action_file_is_scanned(tmp_path: Path) -> None:
    action = tmp_path / ".github" / "actions" / "setup" / "action.yml"
    action.parent.mkdir(parents=True)
    action.write_text(
        "runs:\n  using: composite\n  steps:\n    - uses: a/b@main\n", encoding="utf-8"
    )
    result = _run(tmp_path)
    assert result.returncode == 1
    assert "a/b@main is not pinned" in result.stderr


@pytest.mark.unit
def test_a_repo_without_workflows_passes(tmp_path: Path) -> None:
    assert _run(tmp_path).returncode == 0
