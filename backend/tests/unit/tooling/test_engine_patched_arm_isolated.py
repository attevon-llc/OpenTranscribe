"""The engine's ``patched`` arm never writes the shared checkout (D-020).

``cargo xtask patched`` rewrites ``Cargo.lock`` in place and restores it afterwards. Run in the
checkout, that window made ``M engine/Cargo.lock`` visible to every leg and hook running beside
it: a pipeline run failed three commit hooks and stopped starting legs. The arm therefore runs
in a private copy of the engine workspace.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "engine" / "engine-cargo-hook.sh"


def _function(name: str) -> str:
    text = _SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n(.*?)^\}}\n", text, re.MULTILINE | re.DOTALL)
    assert match, f"{name} is not defined in {_SCRIPT.name}"
    return match.group(1)


def test_the_patched_arm_runs_xtask_only_inside_the_private_copy() -> None:
    body = _function("run_patched")
    assert body.index('cd "$work/engine"') < body.index("xtask patched")
    assert 'CARGO_TARGET_DIR="${CARGO_TARGET_DIR}-patched"' in body


def test_the_private_copy_keeps_the_files_the_build_reads_outside_engine() -> None:
    body = _function("sync_patched_workspace")
    assert '"$REPO_ROOT/engine/" "$work/engine/"' in body
    assert 'ln -sfn "$entry" "$work/$name"' in body
    assert "--exclude target" in body


def test_no_other_arm_runs_the_patched_xtask() -> None:
    call = re.compile(r"^\s*cargo .*xtask patched", re.MULTILINE)
    text = _SCRIPT.read_text(encoding="utf-8")
    assert len(call.findall(text)) == len(call.findall(_function("run_patched"))) == 2
