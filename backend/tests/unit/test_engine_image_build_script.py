"""``scripts/engine-image-build.sh`` hands patched upstream crates to the image as build contexts.

The script only prints its command under ``--dry-run``, so these tests need no Docker. They pin
the owner rule of 2026-12-05: a patched crate comes from a local clone through a named build
context, the default clone path applies only when it exists, an empty variable means crates.io,
and the image records which branch and commit it was built from.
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


def test_empty_variables_build_from_crates_io(clone: tuple[Path, str]) -> None:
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


def test_every_patchable_crate_has_a_default_stage_in_the_dockerfile() -> None:
    """A build context overrides a stage of the same name, so a missing one must fall back."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    for crate in ("scriptrs", "speakrs"):
        assert f"FROM scratch AS {crate}-src" in text, crate
        assert f"from={crate}-src" in text, crate
