"""`40-build.sh`'s baked-version check must cover the engine, which has no `APP_VERSION`.

The check read `APP_VERSION` from the image env and only for backend-derived components, so the
engine (a shipped image, built from `engine/docker/Dockerfile`, with no such build arg) was never
checked: an engine image that stated no version, or the wrong one, passed the build stage. Every
leg `build_one_leg` builds carries `org.opencontainers.image.version`, so the engine is read from
that label. The real `baked_version_of` is extracted from the real script and run against a fake
`docker image inspect` that answers per `--format`, so a rewritten copy cannot pass.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

BUILD_SH = Path(__file__).resolve().parents[3] / "scripts" / "release" / "40-build.sh"

FAKE_DOCKER = """#!/usr/bin/env bash
# docker image inspect --format <fmt> <tag>: the label for the label format, the env otherwise.
fmt="$4"
case "$fmt" in
  *Labels*) printf '%s\\n' "${FAKE_LABEL-}" ;;
  *) printf 'PATH=/usr/bin\\nAPP_VERSION=%s\\n' "${FAKE_APP_VERSION-}" ;;
esac
"""


def _block() -> str:
    text = BUILD_SH.read_text(encoding="utf-8")
    start = text.index("# --- BEGIN baked-version-read ---")
    end = text.index("# --- END baked-version-read ---")
    return text[start:end]


def baked(tmp_path: Path, component: str, **env: str) -> str:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    fake = bindir / "docker"
    fake.write_text(FAKE_DOCKER, encoding="utf-8")
    fake.chmod(0o755)
    script = f'set -uo pipefail\n{_block()}\nbaked_version_of "{component}" "repo:v1-cuda-amd64"\n'
    proc = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{bindir}:/usr/bin:/bin", **env},
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def test_the_engine_version_is_read_from_the_oci_label(tmp_path: Path):
    assert baked(tmp_path, "engine", FAKE_LABEL="0.10.0", FAKE_APP_VERSION="wrong") == "0.10.0"


def test_an_engine_without_the_label_states_no_version(tmp_path: Path):
    """The failure the old loop could not see: empty never equals the release version."""
    assert baked(tmp_path, "engine", FAKE_LABEL="", FAKE_APP_VERSION="0.10.0") == ""


def test_the_backend_images_still_read_app_version(tmp_path: Path):
    for component in ("backend", "lite"):
        assert baked(tmp_path, component, FAKE_LABEL="wrong", FAKE_APP_VERSION="0.10.0") == "0.10.0"


def test_the_check_loop_covers_the_engine_through_the_reader():
    text = BUILD_SH.read_text(encoding="utf-8")
    assert '[engine]="${DOCKERHUB_USERNAME}/opentranscribe-engine"' in text, (
        "the engine is not in the baked-version component map: it is skipped again"
    )
    assert 'baked=$(baked_version_of "$component" "$leg_tag")' in text
