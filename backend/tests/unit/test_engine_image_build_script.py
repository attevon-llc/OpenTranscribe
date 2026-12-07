"""``scripts/engine-image-build.sh`` hands patched upstream crates to the image as build contexts.

The script only prints its command under ``--dry-run``, so these tests need no Docker. By
default the image applies the patches committed under ``engine/upstream/patches`` to the crates.io
packages itself, so no host path is involved; a clone named by ``ENGINE_PATCH_<CRATE>`` replaces
them through a named build context, and the image records its branch and commit.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "engine-image-build.sh"
DOCKERFILE = REPO_ROOT / "engine" / "docker" / "Dockerfile"


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env
    )
    return done.stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, str]:
    """A throwaway crate repository on branch ``ot/v080-topic``; returns (path, short sha)."""
    repo = tmp_path / "scriptrs"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "ot/v080-topic")
    (repo / "Cargo.toml").write_text('[package]\nname = "scriptrs"\n')
    _git(repo, "add", "Cargo.toml")
    _git(repo, "commit", "-q", "-m", "init")
    return repo, _git(repo, "rev-parse", "--short=12", "HEAD")


def _dry_run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    full = {k: v for k, v in os.environ.items() if not k.startswith("ENGINE_PATCH_")}
    full.update(env)
    return subprocess.run(
        [str(SCRIPT), "--dry-run"], capture_output=True, text=True, env=full, check=False
    )


def test_a_configured_clone_becomes_a_named_context_with_its_revision(
    clone: tuple[Path, str],
) -> None:
    path, sha = clone
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": str(path), "ENGINE_PATCH_SPEAKRS": ""})
    assert done.returncode == 0, done.stderr
    assert f"--build-context scriptrs-src={path}" in done.stdout
    assert f"ENGINE_PATCHED_CRATES=scriptrs=ot/v080-topic@{sha}" in done.stdout
    assert "speakrs-src" not in done.stdout


def test_unset_variables_use_no_host_path() -> None:
    """The default build is reproducible anywhere: no clone, wherever one happens to exist."""
    done = _dry_run({})
    assert done.returncode == 0, done.stderr
    assert "--build-context" not in done.stdout
    assert "ENGINE_PATCHED_CRATES=" not in done.stdout


def test_the_dockerfile_applies_the_committed_patches() -> None:
    """Without a build context the build vendors the ledger's patches onto crates.io's package."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "cargo fetch --locked" in text
    assert "xtask -- upstream vendor" in text
    assert "/work/patched/${crate}" in text


def test_empty_variables_build_from_the_committed_patches(clone: tuple[Path, str]) -> None:
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": "", "ENGINE_PATCH_SPEAKRS": ""})
    assert done.returncode == 0, done.stderr
    assert "--build-context" not in done.stdout
    assert "ENGINE_PATCHED_CRATES=" not in done.stdout


def test_a_dirty_clone_is_recorded_as_dirty(clone: tuple[Path, str]) -> None:
    path, sha = clone
    (path / "Cargo.toml").write_text("changed\n")
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": str(path), "ENGINE_PATCH_SPEAKRS": ""})
    assert f"scriptrs=ot/v080-topic@{sha}-dirty" in done.stdout


def test_a_configured_path_that_is_not_a_git_clone_is_an_error(tmp_path: Path) -> None:
    done = _dry_run({"ENGINE_PATCH_SCRIPTRS": str(tmp_path), "ENGINE_PATCH_SPEAKRS": ""})
    assert done.returncode != 0
    assert "not a git clone" in done.stderr


def _script_crates() -> list[str]:
    """The crates the script's ``for crate in ...`` loop offers as build contexts."""
    loop = next(
        line
        for line in SCRIPT.read_text(encoding="utf-8").splitlines()
        if line.startswith("for crate in ")
    )
    return loop.removeprefix("for crate in ").removesuffix("; do").split()


def test_every_patchable_crate_has_a_default_stage_in_the_dockerfile() -> None:
    """A build context overrides a stage of the same name, so a missing one must fall back."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    crates = _script_crates()
    assert {"scriptrs", "speakrs", "cudakit"} <= set(crates)
    for crate in crates:
        assert f"FROM scratch AS {crate}-src" in text, crate
        assert f"from={crate}-src" in text, crate
        # the build stage's loop names the crate (`crate:` or `crate:<dir in its clone>`)
        assert f" {crate}:" in text, crate
