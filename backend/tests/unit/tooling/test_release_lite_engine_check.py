"""Scenario C checks the engine the lite stack actually runs, and names a stopped one.

Rehearsal run 2 (2026-12-10), phase 06b: "no ot-engine container found in project
ot-reltest-lite" although compose had created and started `ot-reltest-lite-ot-engine-1`. The
project was right (the other lite containers are named `opentranscribe-*` by their compose
`container_name`, which does not change their project label); the lookup lists RUNNING
containers only, and the engine had stopped by then. The scenario also built, attributed and
expected `opentranscribe-engine`, while deploy/compose/docker-compose.lite.yml runs `opentranscribe-engine-lite`.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
LITE = REPO_ROOT / "scripts" / "release-tests" / "test-lite-mode.sh"
LITE_COMPOSE = REPO_ROOT / "deploy/compose/docker-compose.lite.yml"


def _lite_engine_repo() -> str:
    """The repository deploy/compose/docker-compose.lite.yml's ot-engine resolves to with no overrides."""
    image = yaml.safe_load(LITE_COMPOSE.read_text(encoding="utf-8"))["services"]["ot-engine"][
        "image"
    ]
    default = re.search(r"\$\{OT_ENGINE_LITE_IMAGE:-([^:}]+):", image)
    assert default, f"unexpected ot-engine image spelling in the lite overlay: {image}"
    return default.group(1).split("/")[-1]


@pytest.mark.unit
def test_lite_scenario_builds_attributes_and_expects_the_lite_overlays_engine() -> None:
    repo = _lite_engine_repo()
    text = LITE.read_text(encoding="utf-8")
    suffix = repo.removeprefix("opentranscribe-")

    builds = re.findall(r"gr_build_missing_release_images .*", text)
    assert builds and all(suffix in b.split() for b in builds), (
        "the build must produce the lite overlay's image",
        builds,
    )
    assert f'*"{repo}:${{LOCAL_IMAGE_TAG}}" ]]' in text, "phase 06b's running-image assertion"
    attributions = re.findall(r"gr_assert_release_images_are_the_code_under_test .*", text)
    assert attributions and all(a.split()[-1] == suffix for a in attributions), attributions
    assert 'opentranscribe-engine:${LOCAL_IMAGE_TAG}"' not in text, (
        "the CUDA engine image is not what a lite stack runs"
    )


def _extract(name: str) -> str:
    out = subprocess.run(
        ["sed", "-n", f"/^{name}() {{/,/^}}/p", str(LITE)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip(), f"{name} not found"
    return out


@pytest.mark.unit
def test_a_stopped_engine_is_named_with_its_state_not_reported_absent(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(
        """#!/bin/bash
case "$1" in
  ps) [[ " $* " == *" -a "* ]] && echo ot-reltest-lite-ot-engine-1; exit 0 ;;
  logs) echo "engine: registration failed: boom"; exit 0 ;;
  inspect) echo "state=restarting exit=2 restarts=4 error="; exit 0 ;;
esac
exit 9
""",
        encoding="utf-8",
    )
    (bindir / "docker").chmod(0o755)
    script = f"""
set -uo pipefail
PATH="{bindir}:$PATH"
TEST_ROOT="{tmp_path}"
LOCAL_IMAGE_TAG=v0.0.0
gr_die() {{ echo "DIE: $*"; exit 1; }}
compose_project_name() {{ echo ot-reltest-lite; }}
overlay_container_name() {{ echo ""; }}
{_extract("phase_06b_engine_check")}
phase_06b_engine_check
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "ot-reltest-lite-ot-engine-1 is not running" in proc.stdout, proc.stdout
    assert "state=restarting exit=2" in proc.stdout, proc.stdout
    assert "registration failed: boom" in proc.stderr, "its log must reach the report"


def _run_06b_with_worker_probe(tmp_path: Path, probe: str) -> subprocess.CompletedProcess[str]:
    """Run phase 06b against a healthy lite engine; ``probe`` is the CPU worker's python3 body."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "docker").write_text(
        f"""#!/bin/bash
case "$1 $2" in
  "inspect ot-engine-x")
    if [[ "$*" == *DeviceRequests* ]]; then echo null; else echo davidamacey/opentranscribe-engine-lite:v0.0.0; fi
    exit 0 ;;
  "exec ot-engine-x")
    [[ "$3" == printenv ]] && {{ echo cpu; exit 0; }}
    exit 0 ;;
  "exec cpu-worker-x")
    {probe}
    ;;
esac
exit 9
""",
        encoding="utf-8",
    )
    (bindir / "docker").chmod(0o755)
    script = f"""
set -uo pipefail
PATH="{bindir}:$PATH"
TEST_ROOT="{tmp_path}"
LOCAL_IMAGE_TAG=v0.0.0
gr_die() {{ echo "DIE: $*"; exit 1; }}
compose_project_name() {{ echo ot-reltest-lite; }}
overlay_container_name() {{ case "$1" in ot-engine) echo ot-engine-x ;; *) echo cpu-worker-x ;; esac; }}
{_extract("phase_06b_engine_check")}
phase_06b_engine_check
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30)


@pytest.mark.unit
def test_a_backend_without_torch_is_confirmed_cpu_only(tmp_path: Path) -> None:
    """The backend carries no torch since v0.8.0 (85-smoke.sh's rule): absent is the pass.

    Rehearsal run 4 died here: the old probe ran `import torch`, which fails on every correct
    image, and reported that as COULD NOT CHECK.
    """
    proc = _run_06b_with_worker_probe(tmp_path, 'echo "TORCH:absent"; exit 0')

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "torch is absent" in proc.stdout, proc.stdout


@pytest.mark.unit
def test_an_importable_torch_fails_the_lite_scenario(tmp_path: Path) -> None:
    proc = _run_06b_with_worker_probe(tmp_path, 'echo "TORCH:present"; exit 0')

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "torch is importable" in proc.stdout, proc.stdout


@pytest.mark.unit
@pytest.mark.parametrize(
    "probe",
    ["exit 126", 'echo "no sentinel here"; exit 0'],
    ids=["probe-cannot-run", "no-sentinel-line"],
)
def test_a_probe_that_cannot_answer_is_could_not_check_never_a_pass(
    tmp_path: Path, probe: str
) -> None:
    proc = _run_06b_with_worker_probe(tmp_path, probe)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "COULD NOT CHECK" in proc.stdout, proc.stdout
