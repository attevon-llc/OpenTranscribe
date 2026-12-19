"""The frontend coverage floors must exist, only ratchet upward, and be evaluated in CI.

`frontend/vitest.config.ts` carries `coverage.thresholds`, but vitest only evaluates them under
`--coverage`. When CI ran plain `npm run test` the floors were decorative and sat 40 points
below measured coverage. Three things are pinned here:

  * all four metrics have a threshold;
  * each is >= the value in FLOOR_TABLE below (raise the table with the config, never lower it);
  * the local frontend gate (scripts/dev/frontend-check.sh) runs the suite with coverage, and CI runs
    it ONCE: as the push-stage `frontend-build` hook in the pre-push leg. The required
    "Frontend Unit Tests (Vitest)" job only reports that leg's result (it used to run the suite
    a second time).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[4]
VITEST_CONFIG = REPO / "frontend" / "vitest.config.ts"
FRONTEND_CHECK = REPO / "scripts" / "dev" / "frontend-check.sh"
CI_WORKFLOW = REPO / ".github" / "workflows" / "pre-commit.yml"
FRONTEND_JOB = "frontend-tests"
PRECOMMIT_CONFIG = REPO / ".pre-commit-config.yaml"
PACKAGE_JSON = REPO / "frontend" / "package.json"

# Ratchet table: the lowest floor each metric may ever have. Raise together with the config.
FLOOR_TABLE: dict[str, float] = {
    "lines": 74.1,
    "statements": 72.8,
    "functions": 71.5,
    "branches": 67.7,
}


def read_thresholds(config_text: str) -> dict[str, float]:
    """Extract the `thresholds: { ... }` block of the coverage config as metric -> value."""
    block = re.search(r"^\s*thresholds:\s*\{(?P<body>[^}]*)\}", config_text, re.MULTILINE)
    assert block, "coverage.thresholds block not found in vitest.config.ts"
    # Strip comments so a commented-out value cannot be read as live.
    body = re.sub(r"//[^\n]*", "", block.group("body"))
    return {m.group(1): float(m.group(2)) for m in re.finditer(r"(\w+)\s*:\s*([0-9.]+)", body)}


def frontend_run_commands(workflow_text: str) -> list[str]:
    """All `run:` strings of the frontend job's steps."""
    jobs = yaml.safe_load(workflow_text)["jobs"]
    assert FRONTEND_JOB in jobs, f"job {FRONTEND_JOB!r} missing from pre-commit.yml"
    return [s["run"] for s in jobs[FRONTEND_JOB]["steps"] if "run" in s]


def test_all_four_metrics_have_a_threshold() -> None:
    thresholds = read_thresholds(VITEST_CONFIG.read_text())
    assert set(thresholds) == set(FLOOR_TABLE)


@pytest.mark.parametrize("metric", sorted(FLOOR_TABLE))
def test_threshold_has_not_been_lowered(metric: str) -> None:
    thresholds = read_thresholds(VITEST_CONFIG.read_text())
    assert thresholds[metric] >= FLOOR_TABLE[metric], (
        f"coverage.thresholds.{metric} = {thresholds[metric]} is below the ratchet floor "
        f"{FLOOR_TABLE[metric]}; floors only go up"
    )


def _push_hook(hook_id: str) -> dict[str, Any]:
    config: dict[str, Any] = yaml.safe_load(PRECOMMIT_CONFIG.read_text(encoding="utf-8"))
    for repo in config["repos"]:
        for hook in repo["hooks"]:
            if hook["id"] == hook_id and "pre-push" in hook.get("stages", []):
                found: dict[str, Any] = hook
                return found
    raise AssertionError(f"no pre-push hook {hook_id!r}")


def test_ci_runs_the_suite_with_coverage_once_in_the_push_leg() -> None:
    entry = _push_hook("frontend-build")["entry"].split()
    assert entry[0] == "scripts/dev/frontend-check.sh"
    # Full mode: --check-only / --related-only would drop the build or the coverage run.
    assert "--check-only" not in entry and "--related-only" not in entry
    jobs = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    push = next(
        s
        for s in jobs["pre-commit-stage"]["steps"]
        if s.get("name") == "Run pre-commit (pre-push stage)"
    )
    assert "--hook-stage pre-push" in push["run"]
    # Skipped only with the other frontend-only hooks on a PR that touches no frontend file.
    assert "frontend-build" not in push["env"]["SKIP"].replace("FRONTEND_ONLY_HOOKS", "")


def test_the_required_frontend_job_reports_and_does_not_rerun_the_suite() -> None:
    commands = "\n".join(frontend_run_commands(CI_WORKFLOW.read_text()))
    for duplicate in ("npm run test", "npm run lint", "check:i18n", "test:audit"):
        assert duplicate not in commands, f"{FRONTEND_JOB} runs `{duplicate}` again"
    job = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))["jobs"][FRONTEND_JOB]
    assert job["name"] == "Frontend Unit Tests (Vitest)", "the required check's name"
    assert "pre-commit-stage" in job["needs"]
    assert "needs.pre-commit-stage.result" in str(job["steps"])
    assert job["if"].startswith("always()"), "a failed leg must report red, not skip"


def test_coverage_syncs_sveltekit_first() -> None:
    # Without `svelte-kit sync` vitest cannot resolve the generated tsconfig and dies at startup.
    package = PACKAGE_JSON.read_text(encoding="utf-8")
    assert '"pretest:coverage": "svelte-kit sync"' in package


def test_local_frontend_gate_runs_coverage() -> None:
    """The commit-stage gate must evaluate the floors, or a drop is first seen in CI."""
    live = "\n".join(
        line
        for line in FRONTEND_CHECK.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )
    assert re.search(
        r'start_step\s+"[^"]*"\s+"[^"]*"\s+npm run (?:--ignore-scripts )?test:coverage\b', live
    ), (
        "scripts/dev/frontend-check.sh must run `npm run test:coverage` (not plain `npm run test`), "
        "or the coverage floors are never checked before a push"
    )
    # `--ignore-scripts` skips `pretest:coverage` (svelte-kit sync); that is only safe while the
    # sync runs once beforehand, or vitest dies on the missing generated tsconfig.
    invocation = live.index("test:coverage")
    if "--ignore-scripts test:coverage" in live:
        assert "npx svelte-kit sync" in live[:invocation], (
            "`npm run --ignore-scripts test:coverage` needs `svelte-kit sync` to run before it"
        )
