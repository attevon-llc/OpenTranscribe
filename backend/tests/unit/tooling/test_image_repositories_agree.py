"""Every image repository name is written once and spelled the same everywhere (XL-4, row 12).

Source: the targets of ``scripts/build/docker-bake.hcl`` (the component list, printed by
``docker buildx bake --print``, which needs no daemon) with
the repository each component publishes to, written in ``scripts/build/docker-build-push.sh``
(``REPO_*`` and ``component_repo``) and ``scripts/security/security-scan.sh`` (``REPO_*`` and
``SCAN_COMPONENT_REPO``, which the release pipeline reads through ``list-repos``). The copies
checked: the two scripts against each other and against the component list, the engine's
``image_tiers.rs`` ``image_for`` (one repository per engine component), and every
``<user>/opentranscribe-<name>`` in the compose files, scripts and Rust code, which must name a
repository of the table. Each check also runs on a fixture copy with one planted difference.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._drift import drift

ROOT = Path(__file__).resolve().parents[4]

#: finding id -> lane that fixes it. Empty: every copy agrees today.
KNOWN_DRIFT: dict[str, str] = {}

BUILD = "scripts/build/docker-build-push.sh"
PUBLISH = "scripts/lib/docker-build-push/publish.sh"
SCAN = "scripts/security/security-scan.sh"
BAKE = "scripts/build/docker-bake.hcl"
TIERS = "engine/crates/ot-engine-server/src/image_tiers.rs"
FILES = [BUILD, PUBLISH, SCAN, BAKE, TIERS]
SCANNED_SUFFIXES = (".sh", ".yml", ".py", ".rs")
SKIP = (
    "docs/design/",
    ".claude/",
    "backend/tests/",
    "scripts/test/selftests/",
    "scripts/engine/fixtures/",
)
REPO_VAR = re.compile(
    r'^REPO_([A-Z_]+)="\$\{DOCKERHUB_USERNAME\}/(opentranscribe-[a-z0-9-]+)"', re.M
)
IMAGE_NAME = re.compile(
    r"(?:davidamacey|\$\{DOCKERHUB_USERNAME(?::-davidamacey)?\})/(opentranscribe-[a-z0-9-]+)"
)


def _repo_vars(text: str) -> dict[str, str]:
    return dict(REPO_VAR.findall(text))


def _resolve(expr: str, repos: dict[str, str]) -> str:
    """``${REPO_ENGINE}-lite`` to ``opentranscribe-engine-lite``."""
    return re.sub(r"\$\{REPO_([A-Z_]+)\}", lambda m: repos[m[1]], expr)


def _bake_components(root: Path) -> set[str]:
    docker = shutil.which("docker")
    assert docker, "docker CLI not on PATH"
    printed = subprocess.run(
        [docker, "buildx", "bake", "-f", str(root / BAKE), "--print"],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout
    return set(json.loads(printed)["target"])


def findings(root: Path) -> dict[str, str]:
    """Every repository name that disagrees with the component table."""
    out: dict[str, str] = {}
    components = _bake_components(root)
    build_text, scan_text = drift.read(root, BUILD), drift.read(root, SCAN)
    build_vars, scan_vars = _repo_vars(build_text), _repo_vars(scan_text)
    if build_vars != scan_vars:
        out["REPO_vars"] = f"build {sorted(build_vars.items())}, scan {sorted(scan_vars.items())}"

    block = re.search(r"SCAN_COMPONENT_REPO=\((.*?)\n\)", scan_text, re.S)
    assert block, f"{SCAN} no longer defines SCAN_COMPONENT_REPO"
    scan_map = {
        c: _resolve(v, scan_vars)
        for c, v in re.findall(r'\[?"?([a-z][a-z0-9-]*)"?\]="([^"]+)"', block[1])
    }
    if set(scan_map) != components:
        out["SCAN_COMPONENT_REPO"] = (
            f"names {sorted(scan_map)}, the component table {sorted(components)}"
        )

    function = re.search(r"component_repo\(\) \{(.*?)\n\}", drift.read(root, PUBLISH), re.S)
    assert function, f"{PUBLISH} no longer defines component_repo"
    build_map = {
        c: _resolve(v, build_vars)
        for c, v in re.findall(r'^\s+([a-z]+)\) echo "([^"]+)"', function[1], re.M)
    }
    engine_rule = re.search(r'engine-\*\) .*echo "\$\{REPO_ENGINE\}\$\{1#engine\}"', function[1])
    for component in sorted(components):
        if component in build_map:
            got = build_map[component]
        elif component.startswith("engine-") and engine_rule:
            got = build_vars["ENGINE"] + component.removeprefix("engine")
        else:
            out[f"component_repo:{component}"] = "no repository in component_repo"
            continue
        if scan_map.get(component) != got:
            out[f"component_repo:{component}"] = (
                f"build says {got}, scan says {scan_map.get(component)}"
            )

    tiers = set(re.findall(r'"(opentranscribe-engine[a-z0-9-]*)"', drift.read(root, TIERS)))
    engines = {r for c, r in scan_map.items() if c.startswith("engine")}
    if tiers != engines:
        out["image_for"] = (
            f"image_tiers.rs names {sorted(tiers)}, the engine components {sorted(engines)}"
        )

    known = set(scan_map.values())
    for rel in drift.tracked_files(root, SCANNED_SUFFIXES, SKIP):
        for name in IMAGE_NAME.findall(drift.read(root, rel)):
            if name not in known:
                out[f"image:{rel}:{name}"] = f"{name} is no repository of the component table"
    return out


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    copied: Path = drift.copy_files(ROOT, tmp_path, FILES)
    return copied


def test_every_image_repository_name_agrees_with_the_component_table() -> None:
    assert len(re.findall("opentranscribe-", drift.read(ROOT, SCAN))) > 5
    drift.assert_known_drift(findings(ROOT), KNOWN_DRIFT)


@pytest.mark.parametrize(
    ("rel", "old", "new", "key"),
    [
        (
            SCAN,
            'REPO_DOCS="${DOCKERHUB_USERNAME}/opentranscribe-docs"',
            'REPO_DOCS="${DOCKERHUB_USERNAME}/opentranscribe-doc"',
            "REPO_vars",
        ),
        (
            SCAN,
            '["engine-rtx40"]="${REPO_ENGINE}-rtx40"',
            '["engine-rtx40"]="${REPO_ENGINE}-rtx4"',
            "component_repo:engine-rtx40",
        ),
        (
            SCAN,
            '[docs]="${REPO_DOCS}"',
            '[docs]="${REPO_DOCS}"\n    [extra]="${REPO_DOCS}"',
            "SCAN_COMPONENT_REPO",
        ),
        (
            PUBLISH,
            'frontend) echo "${REPO_FRONTEND}" ;;',
            'frontend) echo "${REPO_DOCS}" ;;',
            "component_repo:frontend",
        ),
        (TIERS, '"opentranscribe-engine-sm75"', '"opentranscribe-engine-sm76"', "image_for"),
    ],
)
def test_a_planted_repository_difference_is_reported(
    tree: Path, rel: str, old: str, new: str, key: str
) -> None:
    assert findings(tree) == {}
    drift.plant(tree, rel, old, new)
    assert key in findings(tree)


def test_an_image_reference_to_an_unknown_repository_is_reported(tree: Path) -> None:
    (tree / "deploy").mkdir()
    (tree / "deploy" / "x.yml").write_text("image: davidamacey/opentranscribe-bakend:latest\n")
    assert "image:deploy/x.yml:opentranscribe-bakend" in findings(tree)
