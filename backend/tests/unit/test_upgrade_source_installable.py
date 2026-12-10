"""An upgrade source must be installable from published images, not just have ours published.

Rehearsal run 2 (2026-12-10): `ver_upgrade_sources` derived {v0.6.1, v0.5.1} because both
releases' backend and frontend are on Docker Hub. The v0.5.1 hop then died in its own
`opentranscribe.sh start`: its compose pins `quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z`,
which the registry no longer serves ("unauthorized"; `docker manifest inspect`: "no such
manifest"). MinIO withdrew its community images, so this is permanent, not a flaky pull.

These tests source the REAL versions.sh against the repository's REAL release tags (their compose
files never change) and a fake `docker` that serves every image except a withdrawn MinIO one.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
VERSIONS_SH = HERE.parents[2] / "scripts" / "release-tests" / "lib" / "versions.sh"


def _git_root() -> Path:
    out = subprocess.run(
        ["git", "-C", str(HERE), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    return Path(out.stdout.strip()) if out.returncode == 0 else Path("/nonexistent")


GIT_ROOT = _git_root()


def _has_tag(tag: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(GIT_ROOT), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
            capture_output=True,
            check=False,
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(
    not (_has_tag("v0.6.1") and _has_tag("v0.5.1")),
    reason="needs the repository's release tags (a shallow clone has none)",
)

FAKE_DOCKER = """#!/bin/bash
echo "$*" >> "$FAKE_DOCKER_LOG"
[[ "$1 $2" == "manifest inspect" ]] || exit 9
[[ "$3" == *minio/minio:* ]] && { echo "no such manifest: $3" >&2; exit 1; }
exit 0
"""


def _run(tmp_path: Path, body: str, repo_root: Path = GIT_ROOT) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    (bindir / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
    (bindir / "docker").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ.get('PATH', '')}",
        "REPO_ROOT": str(repo_root),
        "OT_HUB_CACHE_DIR": str(tmp_path / "cache"),
        "FAKE_DOCKER_LOG": str(tmp_path / "docker.log"),
        "TO_VERSION": "v0.7.0",
    }
    env.pop("FROM_VERSIONS", None)
    env.pop("OT_UPGRADE_SOURCE_MINORS", None)
    script = f'set -uo pipefail\nsource "{VERSIONS_SH}"\n{body}\n'
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, timeout=120, check=False
    )


@pytest.mark.unit
def test_a_release_pinning_a_withdrawn_image_is_not_installable(tmp_path: Path) -> None:
    proc = _run(tmp_path, "ver_release_installable v0.5.1 && echo YES || echo NO")

    assert proc.stdout.strip() == "NO", proc.stdout + proc.stderr
    assert "quay.io/minio/minio:RELEASE.2025-09-07T16-13-09Z" in proc.stderr, (
        "the skip must name the image that is gone, so the shortfall is attributable"
    )


@pytest.mark.unit
def test_a_release_whose_every_image_is_served_is_installable(tmp_path: Path) -> None:
    proc = _run(tmp_path, "ver_release_installable v0.6.1 && echo YES || echo NO")

    assert proc.stdout.strip() == "YES", proc.stdout + proc.stderr
    probed = (tmp_path / "docker.log").read_text(encoding="utf-8")
    assert "pgsty/silo" in probed and "postgres:" in probed, (
        f"the third-party images must actually be probed, not assumed: {probed}"
    )


@pytest.mark.unit
def test_the_derivation_never_hands_a_hop_an_uninstallable_source(tmp_path: Path) -> None:
    proc = _run(tmp_path, "ver_upgrade_sources")

    sources = [s.split("\t")[0] for s in proc.stdout.splitlines() if s.strip()]
    assert "v0.5.1" not in sources, f"v0.5.1 pins a withdrawn MinIO image: {sources}"
    # Owner decision 2026-12-10: the missing v0.5 hop is replaced by the next-older installable
    # release with a different schema head (the REAL heads, read from the tags with git).
    assert sources == ["v0.6.1", "v0.6.0"], proc.stdout + proc.stderr
    assert "substituted" in proc.stdout.splitlines()[1], proc.stdout


@pytest.mark.unit
def test_dependency_images_resolve_defaults_dedupe_and_skip_our_own(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "docker-compose.yml").write_text(
        """services:
  a:
    image: postgres:17.5-alpine
  b:
    image: "${STORE_IMAGE:-docker.io/pgsty/silo:R1}"
  c:
    image: ${STORE_IMAGE:-docker.io/pgsty/silo:R1}
  d:
    image: davidamacey/opentranscribe-backend:${OT_IMAGE_TAG:-latest}
  e:
    image: ${UNRESOLVABLE}
""",
        encoding="utf-8",
    )
    for args in (
        ["init", "-q"],
        ["add", "docker-compose.yml"],
        ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "x"],
        ["tag", "v9.9.9"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    proc = _run(tmp_path, "ver_release_dependency_images v9.9.9", repo_root=repo)

    assert proc.stdout.splitlines() == ["postgres:17.5-alpine", "docker.io/pgsty/silo:R1"], (
        proc.stdout + proc.stderr
    )
