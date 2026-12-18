"""Ownership repairs run in the stack's own, pinned Redis image (plan 11, CTR-3 step 5).

The managers and dev scripts chown model caches and named volumes from a throwaway container.
They used ``busybox:latest`` and ``alpine:3``: floating tags, pulled from Docker Hub, which an
air-gapped install does not have. The Redis image of ``docker-compose.yml`` is Alpine with
BusyBox ``sh``, ``chown``, ``stat`` and ``find``, and every install (online or offline) already
holds it. ``OT_HELPER_IMAGE`` names it once in ``scripts/lib/common.sh``; ``opentranscribe.sh``
repeats the line for a standalone run. This test keeps every definition equal to the base
file's ``redis`` reference, as ``test_compose_image_pins_watched.py`` does for nginx, and
refuses a helper image named by hand in the scripts that run one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]

#: Every file that defines OT_HELPER_IMAGE.
DEFINERS = ("scripts/lib/common.sh", "opentranscribe.sh")
#: Every file that runs a helper container (CTR-3's Owns line); none may name busybox or alpine.
USERS = (
    "opentranscribe.sh",
    "scripts/lib/common.sh",
    "scripts/ops/fix-model-permissions.sh",
    "scripts/cli/opentr-fresh.sh",
    "scripts/cli/opentr-fresh-ops.sh",
    "scripts/lib/fresh-synonyms.sh",
    "scripts/ops/fix-shared-volume-perms.sh",
)
_DEFINITION = re.compile(r'^OT_HELPER_IMAGE="([^"]+)"$', re.M)
_HAND_NAMED = re.compile(r"\bdocker\s+run\b[^\n]*\b(busybox|alpine)(:\S+)?\s", re.I)


def base_redis_image() -> str:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    image: str = compose["services"]["redis"]["image"]
    return image


def definitions(text: str) -> list[str]:
    return _DEFINITION.findall(text)


def hand_named(text: str) -> list[str]:
    joined = re.sub(r"\\\n\s*", " ", text)
    return [m.group(0).strip() for m in _HAND_NAMED.finditer(joined)]


def test_the_base_redis_image_is_pinned_by_digest():
    assert re.search(r"@sha256:[0-9a-f]{64}$", base_redis_image()), base_redis_image()


@pytest.mark.parametrize("path", DEFINERS)
def test_every_definition_names_the_base_redis_image(path: str):
    found = definitions((ROOT / path).read_text(encoding="utf-8"))
    assert found == [base_redis_image()], f"{path}: OT_HELPER_IMAGE definitions {found}"


@pytest.mark.parametrize("path", USERS)
def test_no_script_names_a_helper_image_by_hand(path: str):
    found = hand_named((ROOT / path).read_text(encoding="utf-8"))
    assert not found, f'{path}: run these in "$OT_HELPER_IMAGE": {found}'


def test_the_checks_can_fire():
    assert definitions('OT_HELPER_IMAGE="redis:8"\nOT_HELPER_IMAGE="x"\n') == ["redis:8", "x"]
    assert hand_named('docker run --rm -v "$d:/m" \\\n    busybox:latest sh -c "chown"\n')
    assert hand_named("docker run --rm alpine:3 stat /x\n")
    assert not hand_named('docker run --rm --entrypoint sh "$OT_HELPER_IMAGE" -c "chown"\n')
