"""An overlay start under a ``--fresh`` stack must stay inside that fresh deployment.

``start_stack_or_die`` used to run a bare ``opentr.sh start dev --with-X``. Run while the stack was
an isolated ``otfresh-<name>`` project (``COMPOSE_PROJECT_NAME`` exported), that recreated its
services under the stock names with the NAS overlay auto-loaded, attached to the LIVE data
directories. The real function is extracted from the library and driven against a stub
``opentr.sh`` that records its arguments.
"""

from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

LIB = Path(__file__).resolve().parents[3] / "scripts" / "lib" / "dev-test-overlays.sh"


def _bash(script: str, env: dict[str, str]) -> str:
    result = subprocess.run(  # fixed argv, stub opentr.sh  # nosec B603 B607
        ["bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _run(tmp_path: Path, project: str, gate_flags: str = "") -> str:
    stub = tmp_path / "opentr.sh"
    stub.write_text('#!/usr/bin/env bash\necho "$@" >> "$OT_ARGS_LOG"\n', encoding="utf-8")
    stub.chmod(0o755)
    args_log = tmp_path / "args.log"
    script = textwrap.dedent(
        f"""
        set -uo pipefail
        eval "$(sed -n '/^overlay_fresh_args()/,/^}}/p' '{LIB}')"
        eval "$(sed -n '/^start_stack_or_die()/,/^}}/p' '{LIB}')"
        compose_project_name() {{ echo '{project}'; }}
        REPO_ROOT='{tmp_path}'
        REPORT_DIR='{tmp_path}'
        start_stack_or_die "mock llm" mock-llm --with-mock-llm
        """
    )
    _bash(script, {"OT_ARGS_LOG": str(args_log), "OT_GATE_START_FLAGS": gate_flags})
    return args_log.read_text(encoding="utf-8").strip()


@pytest.mark.unit
def test_a_fresh_stack_gets_its_overlay_started_inside_the_same_fresh_deployment(tmp_path):
    assert _run(tmp_path, "otfresh-master") == "start dev --fresh master --with-mock-llm"


@pytest.mark.unit
def test_the_stock_stack_is_started_without_a_fresh_flag(tmp_path):
    assert _run(tmp_path, "transcribe-app") == "start dev --with-mock-llm"


@pytest.mark.unit
def test_a_bare_fresh_prefix_with_no_name_is_not_treated_as_a_fresh_stack(tmp_path):
    assert _run(tmp_path, "otfresh-") == "start dev --with-mock-llm"


@pytest.mark.unit
def test_a_stack_started_on_built_legs_is_restarted_on_them_not_rebuilt(tmp_path):
    """The release `test` stage starts on `--local-images <v>`; an overlay start must keep it,
    or opentr.sh would `--build` dev images and the gate would test something else."""
    got = _run(tmp_path, "otfresh-rel-1-0-0", gate_flags="--local-images v1.0.0")
    assert got == "start dev --fresh rel-1-0-0 --local-images v1.0.0 --with-mock-llm"


def _fresh_args(project: str, target: str) -> str:
    script = textwrap.dedent(
        f"""
        set -uo pipefail
        eval "$(sed -n '/^overlay_fresh_args()/,/^}}/p' '{LIB}')"
        compose_project_name() {{ echo '{project}'; }}
        TARGET_ARGS=({target})
        overlay_fresh_args
        """
    )
    return _bash(script, {}).strip()


@pytest.mark.unit
def test_a_requested_fresh_stack_that_is_not_up_yet_still_names_itself():
    """A dry run prints the plan before the fresh stack exists; the printed start command must
    carry the requested --fresh, or it reads as a start of the live stack."""
    assert _fresh_args("", "--fresh hard0") == "--fresh hard0"


@pytest.mark.unit
def test_the_resolved_fresh_project_wins_over_the_requested_target():
    assert _fresh_args("otfresh-a", "--fresh b") == "--fresh a"


@pytest.mark.unit
def test_a_project_target_is_not_a_fresh_target():
    assert _fresh_args("transcribe-app", "--project transcribe-app") == ""


@pytest.mark.unit
def test_the_dry_run_plan_prints_the_same_fresh_args_the_start_uses():
    body = LIB.read_text(encoding="utf-8")
    plan = body[body.index("print_overlay_plan() {") :]
    plan = plan[: plan.index("\n}\n")]
    assert "overlay_fresh_args" in plan
