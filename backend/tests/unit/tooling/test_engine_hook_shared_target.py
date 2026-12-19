"""Each checkout builds the engine hooks into its OWN kept target dir under the main checkout.

History: the push leg took 39 to 49 min locally because each wave worktree compiled the engine
from cold into ``<worktree>/.claude/tmp/cargo-target/hooks`` (pipeline-review N3); one dir shared by
every checkout fixed that, until a measurement (same commit, same ``CARGO_TARGET_DIR``) showed the
shared dir thrashes: cargo's fingerprints include the workspace members' absolute paths, so the
main checkout then a worktree (884 s) rebuilt all 41 crates, and a re-run from the main checkout
rebuilt them again (cargo build cache guide, "Fingerprints": doc.rust-lang.org/cargo/guide/build-cache.html).

So: the main checkout keeps ``<main>/.claude/tmp/cargo-target/<name>``; a worktree gets
``<name>-<first 12 hex of sha256 of its absolute root>`` beside it (the pattern of
``whisper-native/scripts/gate.sh``), so a checkout never evicts another's state and each stays
warm. The engine hooks (``hooks``) and the spike gates (``engine-spikes``) both use the helper
``ot_cargo_target_dir`` in ``main-checkout.sh``. An exported ``CARGO_TARGET_DIR`` still wins, and
``release-tidy.sh --yes`` removes the dirs of checkouts that no longer exist. The real scripts
run against a stub ``cargo`` that records the target dir it was given.
"""

from __future__ import annotations

import hashlib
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


def _key(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:12]


@pytest.mark.parametrize(
    ("script", "name"),
    [("engine-cargo-hook.sh", "hooks"), ("engine-spikes-gate.sh", "engine-spikes")],
)
def test_main_keeps_the_plain_dir_and_a_worktree_gets_a_dir_keyed_by_its_root(
    tmp_path: Path, script: str, name: str
) -> None:
    main, wt = _checkout(tmp_path)
    base = (main / ".claude/tmp/cargo-target").resolve()
    assert _fmt(main, tmp_path, script) == str(base / name)
    assert _fmt(wt, tmp_path, script) == str(base / f"{name}-{_key(wt)}")


def test_two_worktrees_never_share_a_target_dir(tmp_path: Path) -> None:
    main, wt = _checkout(tmp_path)
    other = main / ".claude" / "worktrees" / "other"
    subprocess.run([*GIT, "worktree", "add", "-q", str(other), "-b", "other"], cwd=main, check=True)
    assert _fmt(wt, tmp_path) != _fmt(other, tmp_path)


@pytest.mark.parametrize("script", ["engine-cargo-hook.sh", "engine-spikes-gate.sh"])
def test_an_exported_target_dir_still_wins(tmp_path: Path, script: str) -> None:
    _, wt = _checkout(tmp_path)
    own = str(tmp_path / "lane-target")
    assert _fmt(wt, tmp_path, script, CARGO_TARGET_DIR=own) == own


def test_the_native_whisper_gate_keeps_its_per_checkout_target_key() -> None:
    """Its tests bake env!("CARGO_MANIFEST_DIR") into the binary, so one dir shared by two
    checkouts reused a binary built in a removed worktree (fix 88cf3ff110): the key stays."""
    gate = (REPO / "tools/engine-spikes/whisper-native/scripts/gate.sh").read_text(encoding="utf-8")
    assert "whisper-native-${checkout_key}" in gate
    assert 'checkout_key="$(printf \'%s\' "$crate_dir" | sha256sum' in gate
