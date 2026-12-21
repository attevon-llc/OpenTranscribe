"""The dev-only images (frontend, docs, keycloak test) are built once per pipeline run.

Every ``--local-images`` dev stack ran ``docker compose build frontend docs keycloak`` itself. With
``OT_DEV_IMAGE_SHARE_KEY`` the first stack builds and tags ``<repo>:otrun-<key>``; later stacks tag
that image as their own project tag and build nothing; keycloak (content-tagged by design) is reused
when its tag exists. No key keeps today's behaviour. A stateful fake docker records builds and tags.
"""

from __future__ import annotations

import os
import subprocess  # runs the repo's own shell functions against a fake docker
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
LIB = ROOT / "scripts" / "lib" / "dev-image-share.sh"
FRESH_LIB = ROOT / "scripts" / "release" / "fresh-stack-lib.sh"

# Images live in $FAKE_STATE/images as `ref id` lines. `compose config` answers per $PROJECT_TAG.
FAKE_DOCKER = r"""#!/bin/bash
S="${FAKE_STATE:?}"
touch "$S/images"
case "$1" in
  image)  # image inspect <ref>
    grep -q "^$3 " "$S/images" ;;
  tag)    # tag <src> <dst>
    id="$(grep "^$2 " "$S/images" | head -1 | cut -d' ' -f2)"
    [ -n "$id" ] || exit 1
    grep -v "^$3 " "$S/images" > "$S/images.new"; mv "$S/images.new" "$S/images"
    echo "$3 $id" >> "$S/images"
    echo "tag $2 $3" >> "$S/calls" ;;
  compose)
    shift
    while [ "$1" = -f ]; do shift 2; done
    case "$1" in
      config)
        t="${PROJECT_TAG:?}"
        printf '{"services":{"frontend":{"image":"r/frontend:%s"},"docs":{"image":"r/docs:%s"},"keycloak":{"image":"r/keycloak-test:26-abc"}}}' "$t" "$t" ;;
      build)
        shift
        echo "build $*" >> "$S/calls"
        sleep "${BUILD_SLEEP:-0}"
        [ -z "${BUILD_FAILS:-}" ] || exit 1
        for svc in "$@"; do
          case "$svc" in
            keycloak) ref="r/keycloak-test:26-abc" ;;
            *) ref="r/$svc:${PROJECT_TAG}" ;;
          esac
          echo "$ref id-$svc-$RANDOM$RANDOM" >> "$S/images"
        done ;;
    esac ;;
esac
"""


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bin_dir / "docker").chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    return {"bin": bin_dir, "state": state, "locks": tmp_path / "locks"}


def _build(
    world: dict[str, Path], project_tag: str, *, key: str = "", **env: str
) -> subprocess.CompletedProcess[str]:
    script = (
        f'set -uo pipefail\nsource "{LIB}"\ndev_images_build "-f a.yml" frontend docs keycloak\n'
    )
    # A pipeline run exports OT_DEV_IMAGE_SHARE_KEY (fresh-stack-lib.sh) and the gate container
    # forwards the host environment, so an inherited key turned "no key" into a shared run
    # (D-055). The library sees only what each test sets.
    ambient = {k: v for k, v in os.environ.items() if not k.startswith("OT_DEV_IMAGE_")}
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env={
            **ambient,
            "PATH": f"{world['bin']}:{os.environ['PATH']}",
            "FAKE_STATE": str(world["state"]),
            "PROJECT_TAG": project_tag,
            "OT_DEV_IMAGE_LOCK_DIR": str(world["locks"]),
            **({"OT_DEV_IMAGE_SHARE_KEY": key} if key else {}),
            **env,
        },
    )


def _calls(world: dict[str, Path]) -> list[str]:
    path = world["state"] / "calls"
    return path.read_text().splitlines() if path.exists() else []


def _id(world: dict[str, Path], ref: str) -> str:
    for line in (world["state"] / "images").read_text().splitlines():
        if line.startswith(ref + " "):
            return line.split()[1]
    raise AssertionError(f"{ref} not in the fake daemon")


@pytest.mark.unit
def test_without_a_key_every_stack_builds_all_three_and_tags_nothing_shared(world):
    assert _build(world, "otfresh-a").returncode == 0
    assert _build(world, "otfresh-b").returncode == 0

    builds = [c for c in _calls(world) if c.startswith("build")]
    assert builds == ["build frontend docs keycloak", "build frontend docs"], builds
    assert not any("otrun" in c for c in _calls(world))


@pytest.mark.unit
def test_the_first_stack_builds_and_publishes_the_shared_tags(world):
    proc = _build(world, "otfresh-a", key="run1")

    assert proc.returncode == 0, proc.stderr
    assert [c for c in _calls(world) if c.startswith("build")] == ["build frontend docs keycloak"]
    assert _id(world, "r/frontend:otrun-run1") == _id(world, "r/frontend:otfresh-a")
    assert _id(world, "r/docs:otrun-run1") == _id(world, "r/docs:otfresh-a")


@pytest.mark.unit
def test_a_later_stack_builds_nothing_and_owns_its_own_tag_of_the_same_image(world):
    _build(world, "otfresh-a", key="run1")
    world["state"].joinpath("calls").write_text("")

    proc = _build(world, "otfresh-b", key="run1")

    assert proc.returncode == 0, proc.stderr
    assert not [c for c in _calls(world) if c.startswith("build")], _calls(world)
    assert _id(world, "r/frontend:otfresh-b") == _id(world, "r/frontend:otfresh-a")
    assert _id(world, "r/docs:otfresh-b") == _id(world, "r/docs:otfresh-a")
    assert "nothing to build" in proc.stdout


@pytest.mark.unit
def test_another_runs_images_are_never_reused(world):
    _build(world, "otfresh-a", key="run1")
    world["state"].joinpath("calls").write_text("")

    _build(world, "otfresh-b", key="run2")

    assert [c for c in _calls(world) if c.startswith("build")] == ["build frontend docs"]


@pytest.mark.unit
def test_a_missing_keycloak_image_is_built_even_when_the_others_are_shared(world):
    _build(world, "otfresh-a", key="run1")
    images = world["state"] / "images"
    images.write_text(
        "".join(line + "\n" for line in images.read_text().splitlines() if "keycloak" not in line)
    )
    world["state"].joinpath("calls").write_text("")

    _build(world, "otfresh-b", key="run1")

    assert [c for c in _calls(world) if c.startswith("build")] == ["build keycloak"]


@pytest.mark.unit
def test_a_failed_build_fails_and_publishes_nothing(world):
    proc = _build(world, "otfresh-a", key="run1", BUILD_FAILS="1")

    assert proc.returncode != 0
    assert not (world["state"] / "images").read_text().strip()
    assert not any(c.startswith("tag") for c in _calls(world))


@pytest.mark.unit
def test_concurrent_stacks_of_one_run_build_once(world):
    procs = [
        subprocess.Popen(  # fixed argv, same harness as _build
            ["bash", "-c", f'source "{LIB}"; dev_images_build "-f a.yml" frontend docs keycloak'],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env={
                **os.environ,
                "PATH": f"{world['bin']}:{os.environ['PATH']}",
                "FAKE_STATE": str(world["state"]),
                "PROJECT_TAG": tag,
                "OT_DEV_IMAGE_LOCK_DIR": str(world["locks"]),
                "OT_DEV_IMAGE_SHARE_KEY": "run1",
                "BUILD_SLEEP": "1",
            },
        )
        for tag in ("otfresh-a", "otfresh-b", "otfresh-c")
    ]
    outs = [p.communicate(timeout=60)[0] for p in procs]

    assert [p.returncode for p in procs] == [0, 0, 0], outs
    builds = [c for c in _calls(world) if c.startswith("build")]
    assert len(builds) == 1, builds
    for tag in ("a", "b", "c"):
        assert _id(world, f"r/frontend:otfresh-{tag}") == _id(world, "r/frontend:otrun-run1")


@pytest.mark.unit
def test_the_fresh_stack_bring_up_passes_the_pipeline_run_id_as_the_share_key():
    text = FRESH_LIB.read_text(encoding="utf-8")
    assert 'OT_DEV_IMAGE_SHARE_KEY="${OT_DEV_IMAGE_SHARE_KEY:-${OT_PIPELINE_RUN_ID:-}}"' in text
