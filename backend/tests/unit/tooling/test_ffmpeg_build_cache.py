"""A local BuildKit cache keeps the ffmpeg compile stages, so a rebuild never recompiles ffmpeg.

``scripts/lib/ffmpeg-build-cache.sh`` imports ``type=local`` caches into every leg that has an ffmpeg
stage (backend, lite, the engine images) and ``scripts/build/ffmpeg-cache.sh seed`` writes them from
the container builder (the ``docker`` driver cannot export). Never a registry cache. A fake ``docker``
records every call; nothing is built.
"""

from __future__ import annotations

import os
import shutil
import subprocess  # runs the repo's own shell functions against a fake docker
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
LIB = ROOT / "scripts" / "lib" / "ffmpeg-build-cache.sh"
CLI = ROOT / "scripts" / "build" / "ffmpeg-cache.sh"
BUILD_PUSH = ROOT / "scripts" / "build" / "docker-build-push.sh"

# Fake docker: `buildx build` with --cache-to type=local,dest=D makes D/index.json (unless the
# component is in FAIL_KINDS, matched on the --target), `version` answers the platform.
FAKE_DOCKER = r"""#!/bin/bash
echo "BUILDER=${BUILDX_BUILDER:-} $*" >> "${FAKE_LOG:?}"
case "$1 $2" in
  "version "*|"version --format") echo "linux/amd64"; exit 0 ;;
  "buildx inspect") exit 0 ;;
  "buildx build")
    for kind in ${FAIL_TARGETS:-}; do [[ " $* " == *" --target $kind "* ]] && exit 1; done
    for a in "$@"; do
      case "$a" in type=local,dest=*) d="${a#type=local,dest=}"; d="${d%%,*}"; mkdir -p "$d"; echo '{}' > "$d/index.json" ;; esac
    done
    exit 0 ;;
esac
exit 0
"""


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    """A tiny checkout with the three files the key hashes, a fake docker and a cache root."""
    repo = tmp_path / "repo"
    (repo / "backend" / "docker").mkdir(parents=True)
    (repo / "engine").mkdir()
    shutil.copy(ROOT / "backend/docker/ffmpeg.sh", repo / "backend/docker/ffmpeg.sh")
    shutil.copy(ROOT / "backend/Dockerfile.prod", repo / "backend/Dockerfile.prod")
    shutil.copy(ROOT / "engine/Dockerfile.prod", repo / "engine/Dockerfile.prod")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    return {
        "repo": repo,
        "bin": bin_dir,
        "cache": tmp_path / "cache",
        "log": tmp_path / "docker.log",
    }


def _sh(world: dict[str, Path], body: str, **env: str) -> subprocess.CompletedProcess[str]:
    script = f'set -uo pipefail\nsource "{LIB}"\n{body}\n'
    return subprocess.run(
        ["bash", "-c", script],
        cwd=world["repo"],
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "PATH": f"{world['bin']}:{os.environ['PATH']}",
            "OT_BUILD_CACHE_DIR": str(world["cache"]),
            "FAKE_LOG": str(world["log"]),
            **env,
        },
        check=False,
    )


def _seed_dir(world: dict[str, Path], kind: str) -> Path:
    d = world["cache"] / f"ffmpeg-{kind}"
    d.mkdir(parents=True)
    (d / "index.json").write_text("{}", encoding="utf-8")
    return d


@pytest.mark.unit
def test_no_cache_directory_means_no_import_words(world):
    for comp in ("backend", "lite", "engine", "engine-rtx40", "frontend", "docs"):
        assert _sh(world, f"ffmpeg_cache_words {comp}").stdout == "", comp


@pytest.mark.unit
@pytest.mark.parametrize(
    ("component", "kind"),
    [("backend", "backend"), ("lite", "backend"), ("engine", "engine"), ("engine-sm90", "engine")],
)
def test_a_seeded_directory_is_imported_by_the_components_that_compile_ffmpeg(
    world, component, kind
):
    d = _seed_dir(world, kind)

    out = _sh(world, f"ffmpeg_cache_words {component}").stdout.split("\n")

    assert out[:2] == ["--cache-from", f"type=local,src={d}"], out


@pytest.mark.unit
@pytest.mark.parametrize("component", ["frontend", "docs", "unknown"])
def test_components_without_an_ffmpeg_stage_import_nothing(world, component):
    _seed_dir(world, "backend")
    _seed_dir(world, "engine")

    assert _sh(world, f"ffmpeg_cache_words {component}").stdout == ""


@pytest.mark.unit
def test_the_import_can_be_switched_off(world):
    _seed_dir(world, "backend")

    assert _sh(world, "ffmpeg_cache_words backend", OT_BUILD_FFMPEG_CACHE="false").stdout == ""


@pytest.mark.unit
def test_the_key_follows_the_ffmpeg_inputs_and_nothing_else(world):
    base = _sh(world, "ffmpeg_cache_key").stdout.strip()
    assert len(base) == 16
    (world["repo"] / "backend/Dockerfile.prod").write_text(
        (world["repo"] / "backend/Dockerfile.prod").read_text() + "\n# an unrelated comment\n",
        encoding="utf-8",
    )
    assert _sh(world, "ffmpeg_cache_key").stdout.strip() == base

    script = world["repo"] / "backend/docker/ffmpeg.sh"
    script.write_text(script.read_text() + "\n# bumped\n", encoding="utf-8")
    assert _sh(world, "ffmpeg_cache_key").stdout.strip() != base


@pytest.mark.unit
def test_seeding_exports_a_local_cache_from_the_container_builder_and_never_a_registry(world):
    proc = _sh(world, "ffmpeg_cache_seed")

    assert proc.returncode == 0, proc.stderr
    calls = world["log"].read_text().splitlines()
    builds = [c for c in calls if " buildx build " in c]
    assert len(builds) == 2, calls
    assert all(c.startswith("BUILDER=opentranscribe-builder ") for c in builds), builds
    assert any("--target ffmpeg-build " in c and "backend" in c for c in builds)
    assert any("--target ffmpeg " in c and "engine/Dockerfile.prod" in c for c in builds)
    for c in builds:
        assert "mode=max" in c and "--output type=cacheonly" in c, c
        assert "type=registry" not in c and "--push" not in c, c
    for kind in ("backend", "engine"):
        d = world["cache"] / f"ffmpeg-{kind}"
        assert (d / "index.json").is_file() and (d / ".key").is_file()
        assert not (world["cache"] / f"ffmpeg-{kind}.new").exists()
    assert _sh(world, "ffmpeg_cache_current backend && ffmpeg_cache_current engine").returncode == 0


@pytest.mark.unit
def test_a_changed_input_makes_the_cache_stale_until_it_is_seeded_again(world):
    assert _sh(world, "ffmpeg_cache_seed").returncode == 0
    script = world["repo"] / "backend/docker/ffmpeg.sh"
    script.write_text(script.read_text() + "\n# bumped\n", encoding="utf-8")

    assert _sh(world, "ffmpeg_cache_current backend").returncode == 1
    assert (
        _sh(world, "ffmpeg_cache_ready backend").returncode == 0
    )  # still importable: it can only miss


@pytest.mark.unit
def test_reseeding_imports_the_old_cache_first(world):
    assert _sh(world, "ffmpeg_cache_seed").returncode == 0
    world["log"].write_text("")

    assert _sh(world, "ffmpeg_cache_seed").returncode == 0

    builds = [c for c in world["log"].read_text().splitlines() if " buildx build " in c]
    assert all("--cache-from type=local,src=" in c for c in builds), builds


@pytest.mark.unit
def test_a_failed_seed_fails_and_keeps_the_good_cache_untouched(world):
    assert _sh(world, "ffmpeg_cache_seed").returncode == 0
    keep = (world["cache"] / "ffmpeg-engine" / ".key").read_text()
    (world["cache"] / "ffmpeg-engine" / "marker").write_text("keep", encoding="utf-8")

    proc = _sh(world, "ffmpeg_cache_seed", FAIL_TARGETS="ffmpeg")

    assert proc.returncode == 1
    assert "engine stage failed" in proc.stderr
    assert (world["cache"] / "ffmpeg-engine" / "marker").read_text() == "keep"
    assert (world["cache"] / "ffmpeg-engine" / ".key").read_text() == keep
    assert not (world["cache"] / "ffmpeg-engine.new").exists()


@pytest.mark.unit
def test_a_leg_build_imports_the_cache_through_bake(world):
    """build_one_leg (docker-build-push.sh) adds --set <target>.cache-from=type=local,... per leg."""
    d_backend = _seed_dir(world, "backend")
    d_engine = _seed_dir(world, "engine")
    script = f"""
set -e
source "{BUILD_PUSH}"
build_identity_labels() {{ :; }}
VERSION_FULL=v0
BUILD_MODE=local
DRY_RUN=false
CACHE_FLAG=""
build_leg_tag() {{ echo "r:v0-$2-${{3}}"; }}
docker() {{ echo "docker $*" >> "{world["log"]}"; }}
build_one_leg backend r backend linux/amd64 >/dev/null
build_one_leg engine r engine linux/amd64 >/dev/null
"""
    proc = subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "OT_BUILD_CACHE_DIR": str(world["cache"])},
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = world["log"].read_text()
    assert f"--set backend.cache-from=type=local,src={d_backend}" in calls
    assert f"--set engine.cache-from=type=local,src={d_engine}" in calls


@pytest.mark.unit
def test_the_cache_directory_is_git_ignored():
    result = subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "check-ignore",
            "-q",
            "--no-index",
            ".build-cache/ffmpeg-backend/x",
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0


@pytest.mark.unit
def test_the_cli_documents_itself_without_docker():
    proc = subprocess.run(
        ["bash", str(CLI), "--help"], capture_output=True, text=True, timeout=30, check=False
    )
    assert proc.returncode == 0
    assert "seed" in proc.stdout and "status" in proc.stdout
