"""A ``--fresh`` stack serves the main cache's engine model sets and keeps its own mutable files.

The sets are hash-pinned and immutable, so a throwaway stack must not start with an empty models
directory (the engine then serves nothing until ~15 GB are copied in), and it must not write into
the main cache either (tune file, CUDA kernel cache, ``models verify`` marker are per deployment).
Nothing here starts a container: the shell functions of ``scripts/lib/engine-overlay.sh`` run
against a scratch tree.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
OVERLAY = ROOT / "scripts" / "lib" / "engine-overlay.sh"
BASE = ROOT / "docker-compose.yml"
MARKER = {"schema": 1, "sets": {"diar": {"revision": "r1", "manifest_digest": "d", "files": {}}}}


def _sh(script: str, *, cwd: Path, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(
        ["bash", "-c", f'source "{OVERLAY}"; {script}'],
        cwd=cwd,
        env={"PATH": os.environ["PATH"], **(env or {})},
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def _tree(root: Path) -> dict[str, str]:
    """Every path under ``root`` with its kind, to prove a directory was left untouched."""
    return {
        str(p.relative_to(root)): ("link" if p.is_symlink() else "dir" if p.is_dir() else "file")
        for p in sorted(root.rglob("*"))
    }


@pytest.fixture
def shared(tmp_path: Path) -> Path:
    """A provisioned main cache: two sets, a marker, a licence record, a tune file."""
    main = tmp_path / "main" / "engine"
    (main / "diar" / "r1").mkdir(parents=True)
    (main / "diar" / "r1" / "model.onnx").write_bytes(b"weights")
    (main / "whisper-native" / "turbo" / "r2").mkdir(parents=True)
    (main / "tune").mkdir()
    (main / "tune" / "speakrs.json").write_text("{}")
    (main / "cuda-cache").mkdir()
    (main / "cuda-cache" / "kernel").write_bytes(b"jit")
    (main / "licences").mkdir()
    (main / "licences" / "acceptances.jsonl").write_text('{"set":"nemotron"}\n')
    (main / "engine-provision.json").write_text(json.dumps(MARKER))
    return main


@pytest.fixture
def stack(tmp_path: Path) -> Path:
    path = tmp_path / ".fresh" / "e1" / "engine" / "models"
    path.mkdir(parents=True)
    return path


def _link(stack: Path, shared: Path, cwd: Path) -> None:
    _sh(f'engine_link_shared_models "{stack}" "{shared}"', cwd=cwd)


def test_the_sets_are_linked_to_the_read_only_shared_mount_not_copied(
    tmp_path: Path, shared: Path, stack: Path
) -> None:
    _link(stack, shared, tmp_path)
    for name in ("diar", "whisper-native"):
        link = stack / name
        assert link.is_symlink(), name
        assert os.readlink(link) == f"/models/engine-shared/{name}"
    assert not (stack / "diar" / "r1" / "model.onnx").exists(), "dangling on the host by design"


def test_what_the_engine_writes_stays_in_the_stack_and_never_reaches_the_shared_cache(
    tmp_path: Path, shared: Path, stack: Path
) -> None:
    before = _tree(shared)
    (stack / "tune").mkdir()
    (stack / "cuda-cache").mkdir()
    (stack / "licences").mkdir()
    _link(stack, shared, tmp_path)
    assert _tree(shared) == before, "linking must not write into the shared cache"
    for mutable in ("tune", "cuda-cache", "licences"):
        assert (stack / mutable).is_dir() and not (stack / mutable).is_symlink(), mutable
    assert not (stack / "tune" / "speakrs.json").exists(), "the tune seed is the prepare step's"
    assert not (stack / "cuda-cache" / "kernel").exists(), "a kernel cache is per deployment"


def test_the_marker_and_licence_record_are_seeded_as_copies(
    tmp_path: Path, shared: Path, stack: Path
) -> None:
    (stack / "licences").mkdir()
    _link(stack, shared, tmp_path)
    marker = stack / "engine-provision.json"
    assert not marker.is_symlink()
    assert json.loads(marker.read_text()) == MARKER
    assert (stack / "licences" / "acceptances.jsonl").read_text() == '{"set":"nemotron"}\n'
    assert not (stack / "licences" / "acceptances.jsonl").is_symlink()


def test_a_second_start_keeps_the_stacks_own_files_and_picks_up_new_sets_and_a_newer_marker(
    tmp_path: Path, shared: Path, stack: Path
) -> None:
    (stack / "licences").mkdir()
    _link(stack, shared, tmp_path)
    (stack / "licences" / "acceptances.jsonl").write_text("stack-only\n")
    own_marker = stack / "engine-provision.json"
    own_marker.write_text("stale")
    os.utime(own_marker, (1, 1))
    (shared / "gender" / "r3").mkdir(parents=True)
    _link(stack, shared, tmp_path)
    assert (stack / "gender").is_symlink(), "a set provisioned later is linked on the next start"
    assert json.loads(own_marker.read_text()) == MARKER, "the older marker is refreshed"
    assert (stack / "licences" / "acceptances.jsonl").read_text().splitlines() == [
        "stack-only",
        '{"set":"nemotron"}',
    ], "the stack's own line stays; the main cache's missing line is appended"
    own_marker.write_text("newer-own")
    _link(stack, shared, tmp_path)
    assert own_marker.read_text() == "newer-own", "a marker the stack wrote itself is not replaced"


def test_children_missing_from_a_real_container_dir_are_linked_and_nothing_else_changes(
    tmp_path: Path, shared: Path, stack: Path
) -> None:
    (shared / "whisper-native" / "new-export" / "r9").mkdir(parents=True)
    real = stack / "whisper-native"
    (real / "turbo").mkdir(parents=True)
    (real / "turbo" / "own.bin").write_bytes(b"stack's own")
    _link(stack, shared, tmp_path)
    assert not real.is_symlink()
    link = real / "new-export"
    assert link.is_symlink()
    assert os.readlink(link) == "/models/engine-shared/whisper-native/new-export"
    assert (real / "turbo").is_dir() and not (real / "turbo").is_symlink()
    assert (real / "turbo" / "own.bin").read_bytes() == b"stack's own"


def test_a_new_acceptance_reaches_a_stack_whose_licence_dir_is_not_empty(
    tmp_path: Path, shared: Path, stack: Path
) -> None:
    (stack / "licences").mkdir()
    log = stack / "licences" / "acceptances.jsonl"
    log.write_text('{"set":"own"}')  # no trailing newline
    (shared / "licences" / "acceptances.jsonl").write_text('{"set":"nemotron"}\n{"set":"new"}\n')
    _link(stack, shared, tmp_path)
    assert log.read_text().splitlines() == ['{"set":"own"}', '{"set":"nemotron"}', '{"set":"new"}']
    _link(stack, shared, tmp_path)
    assert len(log.read_text().splitlines()) == 3, "a second link must not duplicate lines"


def test_a_missing_shared_cache_links_nothing_and_does_not_fail(
    tmp_path: Path, stack: Path
) -> None:
    _link(stack, tmp_path / "absent", tmp_path)
    assert _tree(stack) == {}


def test_a_fresh_pin_points_the_shared_mount_at_the_main_cache_engine_dir(tmp_path: Path) -> None:
    out = _sh(
        'FRESH_OVERLAY_DIR=.fresh; fresh_sanitize_name() { echo "$1"; };'
        ' engine_fresh_pin e1; echo "$ENGINE_MODELS_DIR|$ENGINE_SHARED_MODELS_DIR"',
        cwd=tmp_path,
        env={"MODEL_CACHE_DIR": "/data/models"},
    )
    stack_dir, shared_dir = out.strip().split("|")
    assert stack_dir == ".fresh/e1/engine/models"
    assert shared_dir == "/data/models/engine"


def test_the_engine_mounts_the_shared_sets_read_only_beside_its_own_writable_dir() -> None:
    service: dict[str, Any] = yaml.safe_load(BASE.read_text(encoding="utf-8"))["services"][
        "ot-engine"
    ]
    mounts = {
        v.rsplit(":", 2)[-2] if v.endswith(":ro") else v.rsplit(":", 1)[-1]: v
        for v in service["volumes"]
        if isinstance(v, str)
    }
    assert mounts["/models/engine-shared"].startswith("${ENGINE_SHARED_MODELS_DIR:-")
    assert mounts["/models/engine-shared"].endswith(":/models/engine-shared:ro")
    assert mounts["/models/engine"].startswith("${ENGINE_MODELS_DIR:-")
    assert not mounts["/models/engine"].endswith(":ro"), "the engine writes tune, cache, marker"


# ---- the start-time message ----------------------------------------------------------------


def _warn(stack: Path, cwd: Path, **env: str) -> str:
    return _sh(f'engine_warn_unprovisioned "{stack}"', cwd=cwd, env=env)


def test_a_fresh_stack_without_verified_main_models_is_told_the_command_to_run(
    tmp_path: Path, stack: Path
) -> None:
    out = _warn(stack, tmp_path, FRESH_NAME="e1", ENGINE_SHARED_MODELS_DIR="/data/models/engine")
    assert "/data/models/engine" in out
    assert "./scripts/ops/download-models.sh" in out
    assert "--fresh e1" in out
    assert "will not become ready" in out


def test_a_marker_with_no_verified_set_is_not_provisioned(tmp_path: Path, stack: Path) -> None:
    (stack / "engine-provision.json").write_text('{"schema":1,"sets":{}}')
    assert "download-models.sh" in _warn(stack, tmp_path)


def test_a_marker_naming_a_verified_set_is_silent(tmp_path: Path, stack: Path) -> None:
    (stack / "engine-provision.json").write_text(json.dumps(MARKER))
    assert _warn(stack, tmp_path, FRESH_NAME="e1") == ""
    assert _warn(stack, tmp_path) == ""


def test_the_main_stack_message_names_the_pull_and_verify_commands(
    tmp_path: Path, stack: Path
) -> None:
    out = _warn(stack, tmp_path)
    assert "./scripts/ops/download-models.sh" in out
    assert "./opentr.sh engine models pull --set <set>" in out
    assert "--fresh" not in out


def _configure(cwd: Path, models: Path, shared: Path) -> str:
    """A fresh-stack ``engine_configure`` with the secret and key helpers stubbed out."""
    return _sh(
        "engine_ensure_secret() { :; }; live_keys_ensure() { :; }; export FRESH_NAME=e1; "
        f'export ENGINE_MODELS_DIR="{models}" ENGINE_SHARED_MODELS_DIR="{shared}"; '
        "engine_configure",
        cwd=cwd,
    )


def test_engine_configure_links_a_fresh_stack_and_warns_when_the_cache_is_empty(
    tmp_path: Path, shared: Path
) -> None:
    """The wiring: a start builds the stack directory from the shared one and checks it."""
    models = tmp_path / ".fresh" / "e1" / "engine" / "models"
    assert "download-models.sh" not in _configure(tmp_path, models, shared)
    assert (models / "diar").is_symlink()
    assert (models / "engine-provision.json").is_file()
    empty = tmp_path / "empty"
    empty.mkdir()
    out = _configure(tmp_path, tmp_path / ".fresh" / "e2" / "engine" / "models", empty)
    assert "./scripts/ops/download-models.sh" in out
