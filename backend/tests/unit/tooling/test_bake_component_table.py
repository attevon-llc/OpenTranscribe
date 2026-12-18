"""The Bake file and `list-platforms` print one component table (plan 11, CTR-4 step 3).

`scripts/build/docker-bake.hcl` holds the build definition of every published image. Its
`--print` output (Bake reference: "--print ... print the options without building";
https://docs.docker.com/reference/cli/docker/buildx/bake/#print) evaluates the file without a
daemon. `docker-build-push.sh list-platforms` prints `component<TAB>capability<TAB>platforms`,
which the release stages and the scan read. The two must name the same components with the same
capability and platforms, or the build and the scan disagree about what a release contains.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
BAKE = "scripts/build/docker-bake.hcl"
CAPABILITY_LABEL = "org.opentranscribe.capability"

# Needs the docker CLI with its buildx plugin and no daemon: the host, CI's runners and the gate
# image (backend/Dockerfile.test copies Docker's cli-plugins) all have it.
pytestmark = pytest.mark.unit


def bake_table(printed: dict) -> list[str]:
    """`component<TAB>capability<TAB>platforms` per Bake target, sorted like list-platforms."""
    rows = []
    for name, target in printed["target"].items():
        capability = target.get("labels", {}).get(CAPABILITY_LABEL, "")
        rows.append(f"{name}\t{capability}\t{','.join(target.get('platforms', []))}")
    return sorted(rows)


def test_the_table_reader_uses_label_and_platforms() -> None:
    printed = {"target": {"b": {"platforms": ["linux/amd64"], "labels": {CAPABILITY_LABEL: "cpu"}}}}
    assert bake_table(printed) == ["b\tcpu\tlinux/amd64"]


def test_bake_print_and_list_platforms_print_the_same_table() -> None:
    docker = shutil.which("docker")
    assert docker, "docker CLI not on PATH"
    baked = subprocess.run(
        [docker, "buildx", "bake", "-f", BAKE, "--print"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert baked.returncode == 0, baked.stderr
    listed = subprocess.run(
        ["scripts/build/docker-build-push.sh", "list-platforms"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.splitlines()
    assert listed, "list-platforms printed nothing"
    assert bake_table(json.loads(baked.stdout)) == listed
