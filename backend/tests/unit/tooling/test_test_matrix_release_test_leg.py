"""Leg 2a of the test matrix is the release ``test`` stage (R-4).

``release.sh test`` brings up its own fresh stack on the built legs, and its preflight refuses an
OpenTranscribe stack holding the same GPU. So leg 2a needs the dev stack STOPPED, unlike 2b-2d,
and asks for that before the fresh stack spends minutes starting, with the same explicit
``--auto-stop-stack`` consent as stage 3 (never implied by ``--yes``).

The real ``check_release_test_precondition`` runs against a scratch REPO_ROOT holding a stub
``./opentr.sh``; ``service_reachable`` answers from a state file the stub removes on ``stop``.
"""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
MATRIX = REPO / "scripts" / "test" / "test-matrix.sh"


def _function(name: str) -> str:
    out = subprocess.run(
        ["sed", "-n", f"/^{name}()/,/^}}/p", str(MATRIX)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.strip(), f"{name}() not found in test-matrix.sh"
    return out


def _precondition(tmp_path: Path, *, auto_stop: bool) -> tuple[str, bool]:
    repo = tmp_path / "repo"
    repo.mkdir()
    state = tmp_path / "port-5174-up"
    state.write_text("dev stack\n", encoding="utf-8")
    calls = tmp_path / "opentr.log"
    opentr = repo / "opentr.sh"
    opentr.write_text(
        f'#!/bin/bash\necho "$@" >> "{calls}"\n[ "$1" = stop ] && rm -f "{state}"\nexit 0\n',
        encoding="utf-8",
    )
    opentr.chmod(opentr.stat().st_mode | stat.S_IEXEC)
    snippet = f"""
set -uo pipefail
EXIT_PRECONDITION=3
YELLOW=''; NC=''
log_error() {{ echo "ERR: $*" >&2; }}
log_note() {{ echo "INFO: $*" >&2; }}
AUTO_STOP_STACK={str(auto_stop).lower()}
STACK_WAS_STOPPED_BY_US=false
service_reachable() {{ [ -f "{state}" ]; }}
{_function("check_release_test_precondition")}
cd "{repo}" || exit 2
check_release_test_precondition
echo "RC=$?"
echo "STOPPED_BY_US=$STACK_WAS_STOPPED_BY_US"
"""
    proc = subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, timeout=30)
    stopped = calls.exists() and "stop" in calls.read_text(encoding="utf-8")
    return proc.stdout + proc.stderr, stopped


def test_a_running_dev_stack_blocks_leg_2a_and_names_the_escape_hatch(tmp_path: Path) -> None:
    out, stopped = _precondition(tmp_path, auto_stop=False)
    assert not stopped, "the dev stack must never be stopped without --auto-stop-stack"
    assert "RC=3" in out, out
    assert "--auto-stop-stack" in out and "same GPU" in out, out


def test_auto_stop_stack_stops_it_once_and_says_how_to_restart(tmp_path: Path) -> None:
    out, stopped = _precondition(tmp_path, auto_stop=True)
    assert stopped, out
    assert "RC=0" in out and "STOPPED_BY_US=true" in out, out
    assert "./opentr.sh start dev" in out, out


def test_leg_2a_takes_this_precondition_and_not_the_stage_2_one() -> None:
    """CONTROL: run_leg_inner routes 2a to the stopped-stack check, the other stage-2 legs to the
    dev-stack-up check."""
    body = _function("run_leg_inner")
    branch = body[body.index("        2)") : body.index("        3)")]
    assert 'if [[ "$id" == "2a" ]]' in branch
    assert branch.index("check_release_test_precondition") < branch.index(
        "check_stage2_precondition"
    )
