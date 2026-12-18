"""``engine-cargo-hook.sh deny`` exits non-zero on a crate with a denied licence (DEP-6).

The hook's ``run_deny`` is the Rust licence gate. Nothing ran it against a violation, so a gate
that quietly stopped checking would still be green. This plants a one-crate workspace whose
dependency is ``SSPL-1.0`` under an allow list of ``MIT``, and a control with an ``MIT``
dependency, and runs the real hook on each through ``ENGINE_DENY_DIR``. cargo-deny docs:
https://embarkstudios.github.io/cargo-deny/checks/licenses/index.html
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit, pytest.mark.host_venv_only]

ROOT = Path(__file__).resolve().parents[4]
HOOK = ROOT / "scripts" / "engine" / "engine-cargo-hook.sh"


def _workspace(base: Path, dep_licence: str) -> Path:
    (base / "app" / "src").mkdir(parents=True)
    (base / "dep" / "src").mkdir(parents=True)
    (base / "Cargo.toml").write_text('[workspace]\nmembers = ["app"]\nresolver = "2"\n')
    (base / "app" / "Cargo.toml").write_text(
        '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\nlicense = "MIT"\n'
        'publish = false\n[dependencies]\ndep = { path = "../dep" }\n'
    )
    (base / "app" / "src" / "main.rs").write_text("fn main() {}\n")
    (base / "dep" / "Cargo.toml").write_text(
        f'[package]\nname = "dep"\nversion = "0.1.0"\nedition = "2021"\nlicense = "{dep_licence}"\n'
    )
    (base / "dep" / "src" / "lib.rs").write_text("")
    (base / "deny.toml").write_text('[licenses]\nallow = ["MIT"]\n')
    return base


def _run_deny(workspace: Path) -> subprocess.CompletedProcess[str]:
    assert shutil.which("cargo-deny"), (
        "cargo-deny is not installed: cargo install cargo-deny --locked"
    )
    env = {
        **os.environ,
        "ENGINE_DENY_DIR": str(workspace),
        "ENGINE_DENY_ARGS": "--offline",
        "ENGINE_DENY_CHECKS": "licenses",
    }
    subprocess.run(
        ["cargo", "generate-lockfile", "--offline"],
        cwd=workspace,
        check=True,
        capture_output=True,
        timeout=120,
    )
    return subprocess.run(
        ["bash", str(HOOK), "deny"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_run_deny_exits_non_zero_on_a_denied_licence(tmp_path: Path) -> None:
    result = _run_deny(_workspace(tmp_path, "SSPL-1.0"))
    assert result.returncode != 0, result.stderr
    assert "SSPL-1.0" in result.stderr


def test_run_deny_passes_the_permissive_control(tmp_path: Path) -> None:
    result = _run_deny(_workspace(tmp_path, "MIT"))
    assert result.returncode == 0, result.stderr
