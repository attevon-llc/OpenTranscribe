"""scripts/lib/engine-patched-cargo.sh hands cargo patch paths that exist, whatever the caller's cwd.

The helper vendors the patched crates from inside the engine directory, so a relative scratch
directory used to resolve twice: under engine/ for the vendoring and under the caller's cwd for
the [patch] paths. Cargo then got no patch at all and built against the unpatched crates.io
packages, which fails to compile (or, worse, loads models the patches exist for).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
HELPER = REPO / "scripts" / "lib" / "engine-patched-cargo.sh"

# A stand-in cargo: `run ... --out DIR` vendors one crate into DIR; any other call that carries
# --config patch arguments prints them, one per line.
FAKE_CARGO = """#!/bin/bash
out=""
prev=""
for a in "$@"; do
    if [[ "$prev" == "--out" ]]; then out="$a"; fi
    if [[ "$a" == patch.crates-io.* ]]; then echo "PATCH $a"; fi
    prev="$a"
done
if [[ -n "$out" ]]; then
    mkdir -p "$out/fakecrate"
    echo '[package]' > "$out/fakecrate/Cargo.toml"
fi
exit 0
"""


def _run(tmp_path: Path, scratch: str) -> list[str]:
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "Cargo.lock").write_text("# lock\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cargo = bin_dir / "cargo"
    cargo.write_text(FAKE_CARGO)
    cargo.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", str(HELPER), "engine", scratch, "check"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return [
        line.removeprefix("PATCH ")
        for line in result.stdout.splitlines()
        if line.startswith("PATCH ")
    ]


def test_a_relative_scratch_dir_still_patches_every_vendored_crate(tmp_path: Path) -> None:
    patches = _run(tmp_path, "scratch/patched")
    assert len(patches) == 1, patches
    key, _, value = patches[0].partition("=")
    assert key == "patch.crates-io.fakecrate.path"
    path = Path(value.strip('"'))
    assert path.is_absolute(), path
    assert (path / "Cargo.toml").is_file(), f"{path} holds no vendored crate"
    assert not (tmp_path / "engine" / "scratch").exists(), (
        "vendored under engine/ instead of the scratch dir"
    )
