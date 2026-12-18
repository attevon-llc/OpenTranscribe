"""Every end-user launcher provisions the engine's internal secret and knows no diar-native sidecar.

v0.8.0: ``ot-engine`` is a service of ``docker-compose.yml`` and mounts the compose secret
``ot_engine_internal_secret`` from a FILE. ``docker compose up`` fails when that file is missing,
so each launcher that runs ``up`` has to create it first. The ``diar-native`` sidecar overlays are
deleted, so no launcher or the manifest may name them, and the offline package carries the engine
image like every other application image.

Static checks over the scripts (nothing is executed): the secret rule walks each shell function
that runs ``docker compose ... up`` and requires the ensure call in that same function.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]

SHELL_LAUNCHERS = ("opentranscribe.sh", "scripts/ops/opentr-offline.sh")
SECRET_CREATORS = (
    "opentranscribe.sh",
    "setup-opentranscribe.sh",
    "scripts/ops/opentr-offline.sh",
    "scripts/ops/install-offline-package.sh",
    "deploy/windows-installer/run_opentranscribe.bat",
)
SIDECAR_FREE = (
    *SECRET_CREATORS,
    "scripts/build/build-offline-package.sh",
    "scripts/lib/offline-common.sh",
    "scripts/build/build-windows-installer.sh",
    "release-manifest.txt",
    "deploy/windows-installer/INSTALL-WINDOWS.md",
)
SIDECAR_FILES = (
    "docker-compose.diar-native.yml",
    "docker-compose.diar-native-gpu.yml",
    "docker-compose.engine.yml",
)
ENSURE_CALL = re.compile(r"\bensure_engine_secret\b|\bot_engine_internal_secret\b")
# Also a checked `if ! docker compose ... up` (the shape every health-gated bring-up uses).
UP_LINE = re.compile(r"^\s*(?:(?:el)?if\s+!\s+)?(?:docker compose|dc)\b[^#\n]*\bup\b")
FUNC_START = re.compile(r"^(?:function\s+)?([A-Za-z_]\w*)\s*(?:\(\s*\))?\s*\{\s*$")
LAYOUT_MIGRATION = re.compile(
    r"^# --- BEGIN layout-migration ---$.*?^# --- END layout-migration ---$", re.M | re.S
)


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _up_functions_missing_secret(text: str) -> list[str]:
    """Names of shell functions that run ``compose up`` without creating the secret first."""
    missing: list[str] = []
    current: str | None = None
    body: list[str] = []
    for line in [*text.splitlines(), "}"]:
        match = FUNC_START.match(line)
        if match and not line.startswith(" "):
            current, body = match.group(1), []
            continue
        if current is None:
            continue
        if line == "}":
            ups = [i for i, text_line in enumerate(body) if UP_LINE.match(text_line)]
            if ups and not ENSURE_CALL.search("\n".join(body[: ups[0]])):
                missing.append(current)
            current = None
            continue
        body.append(line)
    return missing


def test_checker_fires_on_a_function_that_ups_without_the_secret() -> None:
    """Must-fire control: the walker flags an `up` with no ensure call before it."""
    bad = "cmd_start() {\n    docker compose -f a.yml up -d\n}\n"
    good = "cmd_start() {\n    ensure_engine_secret\n    docker compose -f a.yml up -d\n}\n"
    late = "cmd_start() {\n    docker compose up -d\n    ensure_engine_secret\n}\n"
    assert _up_functions_missing_secret(bad) == ["cmd_start"]
    assert _up_functions_missing_secret(late) == ["cmd_start"]
    assert _up_functions_missing_secret(good) == []
    checked = "up_all() {\n    if ! docker compose -f a.yml up -d --wait; then\n        return 1\n    fi\n}\n"
    assert _up_functions_missing_secret(checked) == ["up_all"]


@pytest.mark.parametrize("rel", SHELL_LAUNCHERS)
def test_every_function_that_runs_compose_up_creates_the_secret_first(rel: str) -> None:
    text = _read(rel)
    assert any(UP_LINE.match(line) for line in text.splitlines()), f"{rel}: no compose up found"
    assert _up_functions_missing_secret(text) == []


@pytest.mark.parametrize("rel", SECRET_CREATORS)
def test_launcher_creates_the_secret_file(rel: str) -> None:
    assert "ot_engine_internal_secret" in _read(rel)


def test_windows_launcher_creates_the_secret_before_compose_up() -> None:
    text = _read("deploy/windows-installer/run_opentranscribe.bat")
    up_at = text.index("up -d")
    assert "ot_engine_internal_secret" in text[:up_at]
    assert "RandomNumberGenerator" in text[:up_at]


def _sidecar_names(text: str) -> list[str]:
    """Sidecar overlay names the text uses, outside the layout-migration block.

    That block (opentranscribe.sh and its verbatim copy in install-offline-package.sh) names every
    overlay an older release shipped in order to move it OUT of an install; it is the one place a
    deleted overlay may still be named.
    """
    text = LAYOUT_MIGRATION.sub("", text)
    return [name for name in SIDECAR_FILES if name in text]


def test_the_sidecar_scan_fires_outside_the_layout_migration_block() -> None:
    """Must-fire control: only the block is exempt, so a name anywhere else still fails."""
    block = (
        "# --- BEGIN layout-migration ---\n"
        "OT_LAYOUT_LEGACY_OVERLAYS=(docker-compose.diar-native.yml)\n"
        "# --- END layout-migration ---\n"
    )
    assert _sidecar_names(block) == []
    assert _sidecar_names(block + "docker compose -f docker-compose.diar-native.yml up\n") == [
        "docker-compose.diar-native.yml"
    ]
    unterminated = block.replace("# --- END layout-migration ---\n", "")
    assert _sidecar_names(unterminated) == ["docker-compose.diar-native.yml"]


@pytest.mark.parametrize("rel", SIDECAR_FREE)
def test_no_launcher_names_a_deleted_sidecar_compose_file(rel: str) -> None:
    assert _sidecar_names(_read(rel)) == []


def test_manifest_ships_the_engine_gpu_overlay() -> None:
    lines = [ln.split("\t")[0] for ln in _read("release-manifest.txt").splitlines()]
    assert "deploy/compose/docker-compose.engine-gpu.yml" in lines


def test_manager_script_loads_engine_gpu_with_the_gpu_overlay() -> None:
    text = _read("opentranscribe.sh")
    assert "deploy/compose/docker-compose.engine-gpu.yml" in text
    assert "print_diar_native_status" not in text
    assert "compose_overlay_diar_native" not in text


@pytest.mark.parametrize(
    "rel", ("scripts/build/build-offline-package.sh", "scripts/build/build-windows-installer.sh")
)
def test_packagers_save_the_engine_image_and_ship_its_gpu_overlay(rel: str) -> None:
    text = _read(rel)
    assert "davidamacey/opentranscribe-engine:${OT_IMAGE_TAG:-latest}" in text
    assert "deploy/compose/docker-compose.engine-gpu.yml" in text
    assert "engine-provision.json" in text


def test_offline_package_tag_sync_loop_covers_the_engine_repo() -> None:
    text = _read("scripts/build/build-offline-package.sh")
    loop = re.search(r"for repo in ([^;]+); do", text)
    assert loop is not None
    assert "opentranscribe-engine" in loop.group(1).split()


def test_offline_manager_loads_the_engine_gpu_overlay() -> None:
    assert "deploy/compose/docker-compose.engine-gpu.yml" in _read("scripts/ops/opentr-offline.sh")


def test_setup_has_no_opensearch_model_menu() -> None:
    text = _read("setup-opentranscribe.sh")
    for gone in (
        "select_opensearch_models",
        "DOWNLOAD_ALL_OPENSEARCH_MODELS",
        "OPENSEARCH_NEURAL_MODEL",
    ):
        assert gone not in text
