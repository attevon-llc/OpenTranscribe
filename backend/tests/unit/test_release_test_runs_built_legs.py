"""The release ``test`` stage runs on the legs ``build`` made, and ``tag`` proves it again.

Before: ``test`` ran beside ``build`` on dev images (``start dev`` always built), so the gate
tested one backend image and the release shipped another, built twice from Dockerfile.prod with
different args (its apt layer keyed ``unset`` against a dated refresh). image_parity.py compared
only pip packages and /app. Now ``build`` runs first, ``60-test.sh`` starts
``--local-images <version>`` and both stages compare image IDs through ``tested-legs-lib.sh``.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
LIB = REPO_ROOT / "scripts" / "release" / "tested-legs-lib.sh"
STAGE = REPO_ROOT / "scripts" / "release" / "60-test.sh"
TAG = REPO_ROOT / "scripts" / "release" / "70-tag.sh"
RELEASE = REPO_ROOT / "scripts" / "release.sh"

LEGS = (
    "backend\tu/opentranscribe-backend\tlinux/amd64\tu/b:v1-cuda-amd64\tsha256:back\n"
    "backend\tu/opentranscribe-backend\tlinux/arm64\tu/b:v1-cuda-arm64\tsha256:backarm\n"
    "engine\tu/opentranscribe-engine\tlinux/amd64\tu/e:v1-cuda-amd64\tsha256:eng\n"
)


def _check(tmp_path: Path, tested: str, arch: str = "amd64") -> tuple[int, str]:
    legs = tmp_path / "legs.tsv"
    legs.write_text(LEGS, encoding="utf-8")
    rec = tmp_path / "tested-images.tsv"
    rec.write_text(tested, encoding="utf-8")
    proc = subprocess.run(
        [
            "bash",
            "-c",
            f'source "{LIB}"; tested_images_are_built_legs "{legs}" "{rec}" {arch}; '
            'rc=$?; echo "$tested_legs_why"; exit $rc',
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return proc.returncode, proc.stdout


GOOD = "# project=p sha=x\nbackend\tsha256:back\tref\not-engine\tsha256:eng\tref\nredis\tsha256:r\tref\n"


def test_the_built_legs_running_pass(tmp_path: Path) -> None:
    assert _check(tmp_path, GOOD)[0] == 0


def test_a_dev_built_backend_fails(tmp_path: Path) -> None:
    rc, why = _check(tmp_path, GOOD.replace("sha256:back\t", "sha256:devbuild\t"))
    assert rc == 1 and "backend" in why


def test_an_engine_that_is_not_the_leg_fails(tmp_path: Path) -> None:
    rc, why = _check(tmp_path, GOOD.replace("sha256:eng", "sha256:other"))
    assert rc == 1 and "ot-engine" in why


def test_a_missing_side_is_a_failure_never_a_pass(tmp_path: Path) -> None:
    rc, why = _check(tmp_path, "backend\tsha256:back\tref\n")
    assert rc == 1 and "ot-engine" in why and "missing" in why
    # No engine leg for this arch at all: not comparable, so not a pass.
    assert _check(tmp_path, GOOD, arch="arm64")[0] == 1


def test_the_stage_starts_on_the_legs_and_tag_reuses_the_same_check() -> None:
    stage = STAGE.read_text(encoding="utf-8")
    assert 'OT_GATE_START_FLAGS="--local-images ${VERSION}"' in stage
    assert re.search(r'fresh_stack_up "\$FRESH_NAME" .*\$OT_GATE_START_FLAGS', stage), (
        "starts on the legs"
    )
    assert "legs.tsv" in stage and "./scripts/release.sh build" in stage, "no legs: precondition"
    assert "tested-legs-lib.sh" in stage and "tested-legs-lib.sh" in TAG.read_text(encoding="utf-8")
    assert not (REPO_ROOT / "scripts" / "release" / "image_parity.py").exists()


def test_build_runs_before_test() -> None:
    text = RELEASE.read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if ln.startswith("STAGES=("))
    stages = line.split("(", 1)[1].rstrip(")").split()
    assert stages.index("build") < stages.index("test") < stages.index("scan")
