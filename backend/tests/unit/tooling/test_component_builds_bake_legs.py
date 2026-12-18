"""Every build leg of `docker-build-push.sh` is a Bake target and names what the old `buildx build` did.

`scripts/lib/component-builds.sh` used to assemble `docker buildx build` command lines by hand.
Each leg is now `docker buildx bake -f scripts/build/docker-bake.hcl --set ... <target>`. Under
`DRY_RUN=true` a leg prints `bake --print` (the resolved definition as JSON; no daemon, nothing
built), so this test runs the real build functions with DRY_RUN and compares each printed
definition with the table the old command lines encoded: image tag, platform, context, Dockerfile,
stage and build args. Docs: https://docs.docker.com/build/bake/reference/ and
https://docs.docker.com/build/bake/overrides/ (`--set`).

Needs the docker CLI with its buildx plugin and no daemon (the same as test_bake_component_table).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
pytestmark = pytest.mark.unit

VERSION = "v9.9.9"
REPO = "davidamacey/opentranscribe"
REFRESH = "2026-01-01"
BUILD_TIME = "2026-01-01T00:00:00Z"

HARNESS = r"""
set -e
cd "$1"
for f in log scan-report-dir build-identity; do source "scripts/lib/$f.sh"; done
for f in platforms build-args publish; do source "scripts/lib/docker-build-push/$f.sh"; done
source scripts/lib/component-platforms.sh
source scripts/lib/component-builds.sh
DOCKERHUB_USERNAME=davidamacey
REPO_BACKEND=$DOCKERHUB_USERNAME/opentranscribe-backend
REPO_BACKEND_LITE=$DOCKERHUB_USERNAME/opentranscribe-backend-lite
REPO_FRONTEND=$DOCKERHUB_USERNAME/opentranscribe-frontend
REPO_DOCS=$DOCKERHUB_USERNAME/opentranscribe-docs
REPO_ENGINE=$DOCKERHUB_USERNAME/opentranscribe-engine
VERSION_FULL=v9.9.9 COMMIT_SHA=abc1234 GIT_SHA_FULL=abc1234abc1234abc1234abc1234abc1234abc12
BUILD_TIME=2026-01-01T00:00:00Z BUILD_MODE=push PUSH_LATEST=false BUILD_CACHE_REGISTRY=false
PLATFORMS="" DRY_RUN=true CACHE_FLAG=""
export OT_APT_SECURITY_REFRESH=2026-01-01 OT_APK_SECURITY_REFRESH=2026-01-01
"$2" ${3:+"$3"}
"""

BACKEND_ARGS = {
    "APP_VERSION": VERSION,
    "GIT_SHA": "abc1234",
    "BUILD_TIME": BUILD_TIME,
    "APT_SECURITY_REFRESH": REFRESH,
}


def _leg(**kw: object) -> dict:
    return kw


# One row per Bake definition a component prints: what the old `buildx build` line named.
EXPECTED: dict[str, list[dict]] = {
    "backend": [
        _leg(
            target="backend",
            context="backend",
            dockerfile="Dockerfile.prod",
            stage="cuda",
            platforms=["linux/amd64"],
            tags=[f"{REPO}-backend:{VERSION}-cuda-amd64"],
            args=BACKEND_ARGS,
        )
    ],
    "lite": [
        _leg(
            target="lite",
            context="backend",
            dockerfile="Dockerfile.prod",
            stage="lite",
            platforms=[f"linux/{arch}"],
            tags=[f"{REPO}-backend-lite:{VERSION}-cpu-{arch}"],
            args={**BACKEND_ARGS, "REQUIREMENTS": "requirements-lite.txt"},
        )
        for arch in ("amd64", "arm64")
    ],
    "frontend": [
        _leg(
            target="frontend",
            context="frontend",
            dockerfile="Dockerfile.prod",
            stage=None,
            platforms=["linux/amd64", "linux/arm64"],
            tags=[f"{REPO}-frontend:{VERSION}"],
            args={"GIT_SHA": "abc1234", "APK_SECURITY_REFRESH": REFRESH},
        )
    ],
    "docs": [
        _leg(
            target="docs",
            context="docs-site",
            dockerfile="Dockerfile.prod",
            stage=None,
            platforms=["linux/amd64", "linux/arm64"],
            tags=[f"{REPO}-docs:{VERSION}"],
            args={
                "DOCS_BASE_URL": "/docs/",
                "OT_VERSION": VERSION,
                "GIT_SHA": "abc1234",
                "APK_SECURITY_REFRESH": REFRESH,
            },
        )
    ],
}

ENGINES = {
    "engine": ("cuda-rtx30,cpu", "runtime", "cuda", ["amd64"]),
    "engine-lite": ("cpu", "runtime-cpu", "cpu", ["amd64", "arm64"]),
    "engine-rtx40": ("cuda-rtx40,cpu", "runtime", "cuda", ["amd64"]),
    "engine-rtx50": ("cuda-rtx50,cpu", "runtime", "cuda", ["amd64"]),
    "engine-sm90": ("cuda-sm90,cpu", "runtime", "cuda", ["amd64"]),
    "engine-sm75": ("cuda-rtx20,cpu", "runtime", "cuda", ["amd64"]),
}
for _name, (_features, _stage, _cap, _arches) in ENGINES.items():
    EXPECTED[_name] = [
        _leg(
            target=_name,
            context=".",
            dockerfile="engine/Dockerfile.prod",
            stage=_stage,
            platforms=[f"linux/{arch}"],
            tags=[f"{REPO}-{_name}:{VERSION}-{_cap}-{arch}"],
            args={"ENGINE_FEATURES": _features, "APT_SECURITY_REFRESH": REFRESH},
        )
        for arch in _arches
    ]

FUNCTION = {
    "backend": "build_backend",
    "lite": "build_backend_lite",
    "frontend": "build_frontend",
    "docs": "build_docs",
}


def printed_definitions(text: str) -> list[dict]:
    """Every JSON document `bake --print` wrote (one per leg), in order."""
    decoder = json.JSONDecoder()
    found, pos = [], 0
    while (pos := text.find("\n{", pos)) != -1:
        doc, end = decoder.raw_decode(text, pos + 1)
        found.append(doc)
        pos = end
    return found


def summarise(definition: dict) -> dict:
    """The comparable fields of the one target a leg printed (no labels, no cache ids)."""
    ((name, target),) = definition["target"].items()
    return {
        "target": name,
        "context": target["context"],
        "dockerfile": target["dockerfile"],
        "stage": target.get("target"),
        "platforms": target["platforms"],
        "tags": target["tags"],
        "args": target["args"],
    }


def run_component(component: str) -> list[dict]:
    function = FUNCTION.get(component, "build_engine")
    arg = component if function == "build_engine" else ""
    done = subprocess.run(
        ["bash", "-c", HARNESS, "harness", str(ROOT), function, arg],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return [summarise(d) for d in printed_definitions(done.stdout + "\n" + done.stderr)]


def comparable(legs: list[dict], component: str) -> list[dict]:
    """Engine args also carry the cargo cache id and optional jobs: keep the ones the table names."""
    if not component.startswith("engine"):
        return legs
    wanted = {"ENGINE_FEATURES", "APT_SECURITY_REFRESH"}
    return [{**leg, "args": {k: v for k, v in leg["args"].items() if k in wanted}} for leg in legs]


def test_printed_definitions_reader_finds_each_document() -> None:
    text = 'noise\n{\n  "a": 1\n}\nmore\n{\n  "b": 2\n}\n'
    assert printed_definitions(text) == [{"a": 1}, {"b": 2}]


@pytest.mark.parametrize("component", sorted(EXPECTED))
def test_each_leg_names_the_tag_platform_dockerfile_stage_and_args_of_the_old_build(
    component: str,
) -> None:
    assert comparable(run_component(component), component) == EXPECTED[component]


def test_a_planted_difference_is_caught() -> None:
    """The comparison is not vacuous: a wrong stage or a dropped arg changes the verdict."""
    legs = run_component("lite")
    planted = [{**leg, "stage": "cuda"} for leg in legs]
    assert planted != EXPECTED["lite"]
    dropped = [
        {**leg, "args": {k: v for k, v in leg["args"].items() if k != "REQUIREMENTS"}}
        for leg in legs
    ]
    assert dropped != EXPECTED["lite"]


def test_dry_run_assembles_no_index() -> None:
    done = subprocess.run(
        ["bash", "-c", HARNESS, "harness", str(ROOT), "build_backend_lite"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert "imagetools" not in done.stdout + done.stderr
    assert "not assembling" in done.stdout
