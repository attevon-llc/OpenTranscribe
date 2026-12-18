"""The FFmpeg.wasm browser smoke is wired into CI and reads files that exist.

A static scan in the style of ``test_engine_gates_wired.py``: a smoke script that no workflow
calls checks nothing, and one whose step runs where the core was never built fails for the wrong
reason. The smoke itself (Chromium, the compiled core) runs in the push-stage CI leg.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "pre-commit.yml"
FRONTEND = REPO_ROOT / "frontend"
SCRIPT = "scripts/wasm-smoke.mjs"


def _steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps: list[dict[str, Any]] = workflow["jobs"]["pre-commit-stage"]["steps"]
    return steps


def _smoke_step() -> dict[str, Any]:
    matches = [s for s in _steps() if SCRIPT in str(s.get("run", ""))]
    assert len(matches) == 1, f"expected exactly one step running {SCRIPT}, found {len(matches)}"
    return matches[0]


def test_one_step_runs_the_smoke_from_the_frontend_directory() -> None:
    assert _smoke_step()["working-directory"] == "frontend"


def test_the_step_runs_only_where_the_core_was_built() -> None:
    # The core is compiled by the push-stage frontend-build hook and cached for that leg only.
    assert "matrix.stage == 'pre-push'" in _smoke_step()["if"]


def test_the_step_comes_after_the_hooks_that_build_the_core() -> None:
    names = [s.get("name", "") for s in _steps()]
    smoke = names.index(_smoke_step()["name"])
    assert smoke > names.index("Run pre-commit (pre-push stage)")


def test_the_script_its_fixture_and_its_browser_package_exist() -> None:
    assert (FRONTEND / SCRIPT).is_file()
    assert (FRONTEND / "ffmpeg-wasm-build" / "test" / "fixtures" / "mp4_aac.mp4").is_file()
    package = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))
    assert "playwright-core" in package["devDependencies"]
    assert package["scripts"]["test:wasm-smoke"] == f"node {SCRIPT}"
