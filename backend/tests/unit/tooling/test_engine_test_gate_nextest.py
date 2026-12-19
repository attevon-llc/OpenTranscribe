"""The engine ``test`` arm runs the workspace tests through cargo-nextest (speed plan H-1).

``cargo test`` runs the test binaries one after another (690 s serial on the push-stage run);
nextest runs them in parallel, one process per test. nextest does not run doctests (nexte.st
"Running tests": doctests are not supported, run ``cargo test --doc``), so each leg is a pair.
The real script runs against stub ``cargo`` and ``cargo-nextest`` binaries that record argv, so
no compile happens. The same pinned nextest version is in the script header and in
``.github/workflows/engine.yml`` (installed by taiki-e/install-action, pinned by commit SHA), and a
host without the tool fails with exit 4 (NOT MEASURED, the code engine-smoke.sh uses), never
silently with the slower ``cargo test``.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "scripts/engine/engine-cargo-hook.sh"
WORKFLOW = REPO / ".github/workflows/engine.yml"
KERNEL_LEG = "-p ot-engine-gpu -p ot-engine-server --features ot-engine-server/kernels --locked"
NOT_MEASURED = 4


def _checkout(tmp_path: Path, *, with_nextest: bool) -> tuple[Path, dict[str, str]]:
    """A copy of the hook script, and an env whose PATH holds only stubs plus git/dirname/sed."""
    root = tmp_path / "repo"
    for rel in (
        "scripts/engine/engine-cargo-hook.sh",
        "scripts/release-tests/lib/main-checkout.sh",
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, root / rel)
    (root / "engine").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "cargo.log"
    (bin_dir / "cargo").write_text(f'#!/bin/sh\necho "$*" >> "{log}"\n')
    (bin_dir / "cargo").chmod(0o755)
    if with_nextest:
        (bin_dir / "cargo-nextest").write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / "cargo-nextest").chmod(0o755)
    for tool in ("git", "dirname", "sed"):
        (bin_dir / tool).symlink_to(shutil.which(tool) or pytest.fail(f"{tool} not on PATH"))
    env = {
        "PATH": str(bin_dir),
        "OT_ENGINE_TEST_FFMPEG": "/nonexistent/ffmpeg",
        "HOME": str(tmp_path),
    }
    return root, env


def _run_test_arm(tmp_path: Path, *, with_nextest: bool) -> subprocess.CompletedProcess[str]:
    root, env = _checkout(tmp_path, with_nextest=with_nextest)
    return subprocess.run(
        [str(root / "scripts/engine/engine-cargo-hook.sh"), "test"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_each_leg_is_nextest_then_doctests(tmp_path: Path) -> None:
    result = _run_test_arm(tmp_path, with_nextest=True)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "cargo.log").read_text().splitlines() == [
        "nextest run --workspace --locked",
        "test --doc --workspace --locked",
        f"nextest run {KERNEL_LEG}",
        f"test --doc {KERNEL_LEG}",
    ]


def test_a_host_without_nextest_fails_loudly_and_never_runs_cargo_test(tmp_path: Path) -> None:
    result = _run_test_arm(tmp_path, with_nextest=False)
    assert result.returncode == NOT_MEASURED
    assert "cargo-nextest is not installed" in result.stderr
    assert re.search(r"cargo install cargo-nextest --locked --version \d+\.\d+\.\d+", result.stderr)
    assert "NOT MEASURED" in result.stderr
    assert not (tmp_path / "cargo.log").exists(), "cargo ran although the tool was missing"


def test_the_pin_in_the_script_header_is_the_one_ci_installs() -> None:
    header = SCRIPT.read_text(encoding="utf-8")
    pinned = re.search(r"^# cargo-nextest pinned: (\d+\.\d+\.\d+)$", header, re.M)
    assert pinned, "the script header must state the pinned cargo-nextest version"
    workflow = WORKFLOW.read_text(encoding="utf-8")
    assert f"tool: nextest@{pinned.group(1)}" in workflow
    assert f"--version {pinned.group(1)}" in header


def test_ci_installs_nextest_by_commit_sha_before_the_test_step() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    install = re.search(r"uses: taiki-e/install-action@([0-9a-f]{40}) # v\d+\.\d+\.\d+", workflow)
    assert install, "taiki-e/install-action must be pinned to a full commit SHA"
    test_step = workflow.index("run: scripts/engine/engine-cargo-hook.sh test")
    assert install.start() < test_step
