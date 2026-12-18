"""`fresh-destroy` must not report success after a silently failed directory reclamation.

A --fresh deployment owns a host tree outside its named volumes: the engine's secret and models
directory (engine_fresh_pin, `.fresh/<name>/engine`). It can be root-owned by a container, so a
bare `rm -rf ... || true` used to leave it on disk while printing success.

The tests extract the REAL source out of `opentr.sh` and drive it via subprocess bash, so a
regression in the actual script fails here -- not a model of the script. Nothing touches a live
checkout: everything runs in `tmp_path`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._opentr_source import opentr_text

REPO_ROOT = Path(__file__).resolve().parents[3]
OPENTR = REPO_ROOT / "opentr.sh"

pytestmark = pytest.mark.skipif(
    not OPENTR.exists(), reason="opentr.sh not present in this checkout"
)


def _extract_reclaim_snippet(source: str) -> str:
    start = source.index('    local engine_dir_left=""')
    success_line = source.index('"✅ Fresh deployment', start)
    # the snippet's own closing "fi" for the if/else, one line after the echo
    end = source.index("\n    fi\n", success_line) + len("\n    fi\n")
    return source[start:end]


def _run_reclaim(tmp_path: Path, *, rm_succeeds: bool, docker_available: bool) -> str:
    source = opentr_text()
    snippet = _extract_reclaim_snippet(source)
    assert "engine_dir_left" in snippet

    engine_dir = tmp_path / "engine"
    engine_dir.mkdir(parents=True)
    (engine_dir / "segmentation.onnx").write_bytes(b"x")

    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()

    if not rm_succeeds:
        # A fake `rm` that always reports failure and never removes anything --
        # simulating a root-owned tree this user cannot delete.
        (bin_dir / "rm").write_text("#!/bin/sh\nexit 1\n")
        (bin_dir / "rm").chmod(0o755)

    # A fake `docker` ALWAYS shadows the real one on PATH (this host has a real
    # docker daemon reachable from a bare `docker` on PATH -- this test must
    # never touch it). "succeeds" (exit 0) is a no-op fake chown, so the
    # underlying rm still can't remove the tree -- proving the code reports
    # failure honestly even when docker IS present but the reclaim still
    # doesn't work. "unavailable" makes it exit 127 like a real missing binary
    # would via `command -v`, without ever exposing the real one.
    (bin_dir / "docker").write_text(
        "#!/bin/sh\nexit 0\n" if docker_available else "#!/bin/sh\nexit 127\n"
    )
    (bin_dir / "docker").chmod(0o755)

    script = (
        "fresh_synonyms_reclaim() { :; }\n"
        f'run_reclaim() {{\nengine_dir="{engine_dir}"\n{snippet}\n}}\n'
        "run_reclaim\n"
    )
    # bin_dir FIRST so the fake docker/rm are found ahead of the real ones.
    # OT_HELPER_IMAGE comes from scripts/lib/common.sh, which opentr.sh sources first.
    env = {
        "HOME": str(tmp_path),
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "OT_HELPER_IMAGE": "helper:test",
    }
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def test_a_failed_reclaim_reports_failure_not_success(tmp_path: Path):
    """The live bug, reproduced: `rm -rf` fails (root-owned tree), and the
    output must say so -- never the fixed '✅ ... destroyed' line regardless of
    outcome."""
    output = _run_reclaim(tmp_path, rm_succeeds=False, docker_available=True)

    assert "✅" not in output
    assert "INCOMPLETE" in output
    assert str(tmp_path / "engine") in output


def test_a_failed_reclaim_leaves_the_directory_and_its_contents_on_disk(tmp_path: Path):
    output = _run_reclaim(tmp_path, rm_succeeds=False, docker_available=True)
    assert "INCOMPLETE" in output  # sanity: same run as above

    engine_dir = tmp_path / "engine"
    assert engine_dir.is_dir()
    assert (engine_dir / "segmentation.onnx").is_file()


def test_a_successful_reclaim_still_reports_success(tmp_path: Path):
    """Control: the ordinary case (rm actually works) must still print the
    original success line, unregressed by the new failure-reporting path."""
    output = _run_reclaim(tmp_path, rm_succeeds=True, docker_available=True)

    assert "✅" in output
    assert "destroyed" in output
    assert "INCOMPLETE" not in output
    assert not (tmp_path / "engine").exists()


def test_the_reclaim_snippet_extractor_finds_the_real_block():
    """Must-fire control: proves the extractor is reading the actual fix, not
    an empty/missing region that would make every test above vacuous."""
    source = opentr_text()
    snippet = _extract_reclaim_snippet(source)

    assert "docker run --rm" in snippet
    assert "${OT_HELPER_IMAGE:?" in snippet
    assert 'rm -rf "$engine_dir"' in snippet
