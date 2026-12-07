"""``scripts/lib/model-cache-dir.sh`` resolves MODEL_CACHE_DIR against the MAIN checkout.

A compose file that bind-mounts `${MODEL_CACHE_DIR:-./models}` resolves a relative source against
the project dir, which from a git worktree is the worktree, so docker created empty root-owned
`models/huggingface` there and every GPU test failed with PermissionError on the HF cache
(observed 2026-11-05). The library is sourced by opentr.sh, the gate container, the release
rehearsals and the engine diarization gate.

These tests build a throwaway git repo + real `git worktree`, copy the real library into it and
source it from the worktree. No docker daemon, no image, no GPU.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
LIB = REPO_ROOT / "scripts" / "lib" / "model-cache-dir.sh"
LIBS = ("model-cache-dir.sh", "env_reader.py")

pytestmark = pytest.mark.skipif(not LIB.exists(), reason="library not present")

_PROBE = (
    "source scripts/lib/model-cache-dir.sh; "
    'dir="$(resolve_model_cache_dir "$PWD")"; '
    'require_model_cache_dir "$dir" || exit $?; '
    'echo "MODEL_CACHE_DIR=$dir"'
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def layout(tmp_path):
    """A main checkout (with the library and models/) and a linked worktree of it."""
    main = tmp_path / "main"
    (main / "scripts" / "lib").mkdir(parents=True)
    for name in LIBS:
        shutil.copy(REPO_ROOT / "scripts" / "lib" / name, main / "scripts" / "lib" / name)
    (main / "models" / "huggingface" / "hub").mkdir(parents=True)
    _git(tmp_path, "init", "-q", str(main))
    _git(main, "add", "-A", "-f")
    _git(main, "commit", "-q", "-m", "init")
    worktree = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", str(worktree))
    return {"main": main, "wt": worktree}


def _run(layout, env_extra=None, path_prefix=None):
    env = {k: v for k, v in os.environ.items() if k != "MODEL_CACHE_DIR"}
    if path_prefix:
        env["PATH"] = f"{path_prefix}{os.pathsep}{env['PATH']}"
    env.update(env_extra or {})
    return subprocess.run(
        ["bash", "-c", _PROBE],
        cwd=layout["wt"],
        env=env,
        capture_output=True,
        text=True,
    )


def test_worktree_default_resolves_to_main_checkout_models(layout):
    # models/ is NOT in git history of the worktree (it is untracked in main), exactly the
    # real-world shape.
    assert not (layout["wt"] / "models").exists()
    r = _run(layout)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"MODEL_CACHE_DIR={layout['main'] / 'models'}" in r.stdout
    assert not (layout["wt"] / "models").exists()


def test_relative_value_is_resolved_against_main_not_worktree(layout):
    shutil.copytree(layout["main"] / "models", layout["main"] / "cache2")
    r = _run(layout, env_extra={"MODEL_CACHE_DIR": "./cache2"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"MODEL_CACHE_DIR={layout['main'] / 'cache2'}" in r.stdout


def test_env_file_value_of_main_checkout_is_honoured(layout):
    probe = subprocess.run(["python3", "-c", "import dotenv"], capture_output=True)
    if probe.returncode != 0:
        pytest.skip("system python3 has no python-dotenv")
    shutil.copytree(layout["main"] / "models", layout["main"] / "fromenv")
    (layout["main"] / ".env").write_text("MODEL_CACHE_DIR=./fromenv  # comment\n")
    r = _run(layout)
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"MODEL_CACHE_DIR={layout['main'] / 'fromenv'}" in r.stdout


def test_missing_dir_is_refused_with_exit_3(layout):
    r = _run(layout, env_extra={"MODEL_CACHE_DIR": str(layout["main"] / "nope")})
    assert r.returncode == 3, r.stdout + r.stderr
    assert "does not exist" in r.stderr


def test_dir_without_model_caches_is_refused(layout):
    empty = layout["main"] / "emptymodels"
    (empty / "huggingface").mkdir(parents=True)  # the docker-created stub shape
    r = _run(layout, env_extra={"MODEL_CACHE_DIR": str(empty)})
    assert r.returncode == 3, r.stdout + r.stderr
    assert "no model cache" in r.stderr


def test_dir_owned_by_another_user_is_refused(layout, tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    # Reports every path as owned by root, as docker-created stubs are.
    (fakebin / "stat").write_text("#!/usr/bin/env bash\necho 0\n")
    (fakebin / "stat").chmod(0o755)
    if os.getuid() == 0:
        pytest.skip("running as root: uid 0 is the invoking user")
    r = _run(layout, path_prefix=str(fakebin))
    assert r.returncode == 3, r.stdout + r.stderr
    assert "owned by uid 0" in r.stderr
