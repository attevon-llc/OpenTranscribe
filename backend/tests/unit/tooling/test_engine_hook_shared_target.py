"""Every checkout of the repo builds the engine hooks into ONE kept target dir (pipeline-review N3).

The engine spike gate (``engine-spikes-gate.sh``) follows the same rule (speed plan H-4): its
default was ``<this checkout>/.claude/tmp/cargo-target/engine-spikes``, so every wave worktree
compiled the spike workspace from cold (``engine-spikes-test`` 107.9 s, ``-clippy`` 70.4 s).
The native-Whisper spike gate is the one deliberate exception, pinned below.

The push leg took 39 to 49 min locally and 7 to 8 min in CI: each wave worktree compiled the
engine from cold into its own ``<worktree>/.claude/tmp/cargo-target/hooks``. The default is now
the main checkout's ``.claude/tmp/cargo-target/hooks`` (registry crates are built once and reused;
cargo's build-directory lock serialises two writers), an exported ``CARGO_TARGET_DIR`` still wins,
and ``release-tidy.sh --yes`` (run at every wave end) cleans it. The real script runs against a
stub ``cargo`` that records the target dir it was given.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def _checkout(tmp_path: Path) -> tuple[Path, Path]:
    main = tmp_path / "main"
    for rel in (
        "scripts/engine/engine-cargo-hook.sh",
        "scripts/engine/engine-spikes-gate.sh",
        "scripts/release-tests/lib/main-checkout.sh",
    ):
        (main / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / rel, main / rel)
    (main / "engine").mkdir()
    (main / "engine" / "Cargo.toml").write_text("[workspace]\n")
    (main / "tools" / "engine-spikes").mkdir(parents=True)
    (main / "tools" / "engine-spikes" / "Cargo.toml").write_text("[workspace]\n")
    subprocess.run([*GIT, "init", "-q", "-b", "main"], cwd=main, check=True)
    subprocess.run([*GIT, "add", "."], cwd=main, check=True)
    subprocess.run([*GIT, "commit", "-q", "-m", "init"], cwd=main, check=True)
    wt = main / ".claude" / "worktrees" / "wave"
    subprocess.run([*GIT, "worktree", "add", "-q", str(wt), "-b", "wave"], cwd=main, check=True)
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "cargo").write_text(f'#!/bin/sh\necho "$CARGO_TARGET_DIR" >> "{tmp_path}/cargo.log"\n')
    (stub / "cargo").chmod(0o755)
    return main, wt


def _fmt(checkout: Path, tmp_path: Path, script: str = "engine-cargo-hook.sh", **env: str) -> str:
    run_env = {k: v for k, v in os.environ.items() if k != "CARGO_TARGET_DIR"}
    run_env["PATH"] = f"{tmp_path / 'bin'}:{os.environ['PATH']}"
    subprocess.run(
        [str(checkout / "scripts/engine" / script), "fmt"],
        env={**run_env, **env},
        check=True,
        capture_output=True,
        timeout=60,
    )
    return (tmp_path / "cargo.log").read_text().splitlines()[-1]


def test_a_worktree_builds_into_the_main_checkouts_kept_target_dir(tmp_path: Path) -> None:
    main, wt = _checkout(tmp_path)
    shared = str((main / ".claude/tmp/cargo-target/hooks").resolve())
    assert _fmt(wt, tmp_path) == shared
    assert _fmt(main, tmp_path) == shared


def test_an_exported_target_dir_still_wins(tmp_path: Path) -> None:
    _, wt = _checkout(tmp_path)
    own = str(tmp_path / "lane-target")
    assert _fmt(wt, tmp_path, CARGO_TARGET_DIR=own) == own


def test_release_tidy_cleans_the_kept_dir_at_wave_end() -> None:
    tidy = (REPO / "scripts/release/release-tidy.sh").read_text(encoding="utf-8")
    assert '"$MAIN_ROOT/.claude/tmp/cargo-target/hooks"' in tidy


def test_a_worktree_builds_the_spike_gates_into_the_main_checkouts_kept_target_dir(
    tmp_path: Path,
) -> None:
    main, wt = _checkout(tmp_path)
    shared = str((main / ".claude/tmp/cargo-target/engine-spikes").resolve())
    assert _fmt(wt, tmp_path, "engine-spikes-gate.sh") == shared
    assert _fmt(main, tmp_path, "engine-spikes-gate.sh") == shared


def test_an_exported_target_dir_still_wins_for_the_spike_gates(tmp_path: Path) -> None:
    _, wt = _checkout(tmp_path)
    own = str(tmp_path / "lane-target")
    assert _fmt(wt, tmp_path, "engine-spikes-gate.sh", CARGO_TARGET_DIR=own) == own


def test_the_native_whisper_gate_keeps_its_per_checkout_target_key() -> None:
    """Its tests bake env!("CARGO_MANIFEST_DIR") into the binary, so one dir shared by two
    checkouts reused a binary built in a removed worktree (fix 88cf3ff110): the key stays."""
    gate = (REPO / "tools/engine-spikes/whisper-native/scripts/gate.sh").read_text(encoding="utf-8")
    assert "whisper-native-${checkout_key}" in gate
    assert 'checkout_key="$(printf \'%s\' "$crate_dir" | sha256sum' in gate
