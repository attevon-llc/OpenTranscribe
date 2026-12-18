"""Every lookup of a rehearsal stack's containers uses the stack's real compose project.

Rehearsal run 2 (2026-12-10): Scenarios A and B run under the installer's stock `opentranscribe`
compose project; `TEST_PROJECT_NAME` (`ot-reltest-fresh`, `ot-reltest-upgrade`) is only a cleanup
label namespace there. Two lookups filtered on the label namespace and found nothing:
`ac_engine_container` (covered in test_release_engine_ready_budget.py) and `85-smoke.sh`'s
`assert_engine_roles`. `lib/scenario-targeting.sh`'s `GR_SCENARIO_PROJECT` is the one statement of
the project; these tests run it rather than restating its answer.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
TARGETING = REPO_ROOT / "scripts" / "release-tests" / "lib" / "scenario-targeting.sh"
SMOKE = REPO_ROOT / "scripts" / "release" / "85-smoke.sh"


def _project(scenario: str, label_namespace: str) -> str:
    proc = subprocess.run(
        ["bash", "-c", 'source "$1" && printf %s "$GR_SCENARIO_PROJECT"', "_", str(TARGETING)],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "REPO_ROOT": str(REPO_ROOT),
            "TEST_SCENARIO": scenario,
            "TEST_PROJECT_NAME": label_namespace,
        },
    )
    return proc.stdout


@pytest.mark.unit
@pytest.mark.parametrize(
    ("scenario", "namespace", "project"),
    [
        ("fresh-install", "ot-reltest-fresh", "opentranscribe"),
        ("upgrade", "ot-reltest-upgrade", "opentranscribe"),
        ("lite-mode", "ot-reltest-lite", "ot-reltest-lite"),
    ],
)
def test_scenario_project_is_the_stack_project(scenario: str, namespace: str, project: str) -> None:
    assert _project(scenario, namespace) == project


@pytest.mark.unit
def test_smoke_asks_scenario_targeting_for_the_install_stack_project() -> None:
    text = SMOKE.read_text(encoding="utf-8")

    assert 'assert_engine_roles "${TEST_PROJECT_NAME' not in text, (
        "TEST_PROJECT_NAME is a cleanup label namespace, not the install stack's compose project"
    )
    assert "scenario-targeting.sh" in text and "GR_SCENARIO_PROJECT" in text, (
        "85-smoke must resolve the project from scenario-targeting.sh, not restate it"
    )
