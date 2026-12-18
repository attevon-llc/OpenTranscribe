"""``engine-cargo-hook.sh shear`` covers every Rust workspace under engine/, not only engine/.

The kernels crates and the fuzz crate each declare their own ``[workspace]``, so a
``cargo shear`` run from ``engine/`` never reads their manifests. The script is driven with a
stub ``cargo`` and ``cargo-shear`` that record where they ran; no real cargo is needed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[4]
_HOOK = _REPO / "scripts" / "engine" / "engine-cargo-hook.sh"

#: Every manifest under engine/ that opens its own workspace, relative to engine/.
_WORKSPACES = (
    ".",
    "kernels/ot-engine-kernels",
    "kernels/ot-nn-kernels",
    "kernels/ot-whisper-kernels",
    "fuzz",
)

_STUB_CARGO = """#!/bin/bash
printf '%s\\t%s\\n' "$PWD" "$*" >> "$STUB_LOG"
if [[ -n "${STUB_FAIL_IN:-}" && "$PWD" == *"$STUB_FAIL_IN" ]]; then
    exit 1
fi
"""


def _run(tmp_path: Path, *, fail_in: str = "", with_shear: bool = True):
    stubs = tmp_path / "bin"
    stubs.mkdir()
    cargo = stubs / "cargo"
    cargo.write_text(_STUB_CARGO)
    cargo.chmod(0o755)
    if with_shear:
        (stubs / "cargo-shear").write_text("#!/bin/bash\nexit 0\n")
        (stubs / "cargo-shear").chmod(0o755)
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{stubs}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "STUB_LOG": str(log),
        "STUB_FAIL_IN": fail_in,
        "CARGO_TARGET_DIR": str(tmp_path / "target"),
    }
    result = subprocess.run(
        [str(_HOOK), "shear"], env=env, capture_output=True, text=True, timeout=60, check=False
    )
    calls = [line.split("\t") for line in log.read_text().splitlines()] if log.exists() else []
    return result, calls


def test_the_workspace_list_is_every_manifest_that_opens_a_workspace():
    """The expectation above must not drift from the tree: a new workspace needs a shear run."""
    found = sorted(
        str(path.parent.relative_to(_REPO / "engine"))
        for path in (_REPO / "engine").rglob("Cargo.toml")
        if "[workspace]" in path.read_text(encoding="utf-8")
        and not {"target", "upstream", "node_modules"} & set(path.parts)
    )
    assert found == sorted(_WORKSPACES)


def test_shear_runs_in_every_workspace(tmp_path):
    result, calls = _run(tmp_path)

    assert result.returncode == 0, result.stderr
    ran = sorted(Path(cwd).relative_to(_REPO / "engine").as_posix() for cwd, _ in calls)
    assert ran == sorted(_WORKSPACES)
    assert all(args == "shear --locked --deny-warnings" for _, args in calls)


def test_one_failing_workspace_fails_the_gate_after_the_others_ran(tmp_path):
    result, calls = _run(tmp_path, fail_in="kernels/ot-nn-kernels")

    assert result.returncode != 0
    assert len(calls) == len(_WORKSPACES), "a failure must not hide the remaining workspaces"
    assert "kernels/ot-nn-kernels" in result.stderr


def test_a_missing_cargo_shear_is_still_refused(tmp_path):
    result, calls = _run(tmp_path, with_shear=False)

    assert result.returncode != 0
    assert calls == []
    assert "cargo-shear is not installed" in result.stderr


def test_the_stub_would_notice_a_run_that_skipped_a_workspace(tmp_path):
    """Control: the ``ran`` comparison is not vacuous."""
    _, calls = _run(tmp_path)
    ran = sorted(Path(cwd).relative_to(_REPO / "engine").as_posix() for cwd, _ in calls)

    assert ran != sorted(_WORKSPACES[:-1])
    assert os.path.isdir(_REPO / "engine" / "fuzz")
