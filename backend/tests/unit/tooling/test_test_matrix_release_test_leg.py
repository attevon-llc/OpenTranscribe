"""Leg 2a of the test matrix is the release ``test`` stage (R-4).

``release.sh test`` brings up its own fresh stack on the built legs, and its preflight refuses an
OpenTranscribe stack holding the same GPU. So leg 2a needs the dev stack STOPPED, unlike 2b-2d,
and asks for that before the fresh stack spends minutes starting, with the same explicit
``--auto-stop-stack`` consent as stage 3 (never implied by ``--yes``).

The real ``check_release_test_precondition`` runs against a scratch REPO_ROOT holding a stub
``./opentr.sh``; ``service_reachable`` answers from a state file the stub removes on ``stop``.
"""

from __future__ import annotations

import re
import stat
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._matrix_scratch import MATRIX
from tests.unit.tooling._matrix_scratch import REPO
from tests.unit.tooling._matrix_scratch import git
from tests.unit.tooling._matrix_scratch import run_matrix
from tests.unit.tooling._matrix_scratch import scratch_repo

pytestmark = pytest.mark.unit

TEST_STAGE = REPO / "scripts" / "release" / "60-test.sh"
_ROUTE_CMD = "backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json"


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


# ── T-13: the frontend phase runs once per round ─────────────────────────────────────────────
#
# Leg 2a's frontend phase (frontend-check.sh) is the check leg 1.1b's frontend-build hook runs.
# test-matrix.sh hands 60-test.sh the status.tsv that holds a 1.1b PASS row for this clean commit;
# without one, the full gate runs.


def _status(root: Path, rows: list[tuple[str, str, str]]) -> Path:
    run = root / ".test-matrix" / "20261218T000000Z"
    run.mkdir(parents=True)
    path = run / "status.tsv"
    path.write_text("".join(f"{leg}\t{verdict}\t{commit}\t5\n" for leg, verdict, commit in rows))
    return path


def _dry_2a(root: Path) -> str:
    proc = run_matrix(root, "--dry-run", "--only", "2a")
    assert proc.returncode == 0, proc.stderr
    [line] = [ln for ln in proc.stderr.splitlines() if ln.startswith("[dry-run] 2a ")]
    return line


def test_a_1_1b_pass_on_this_commit_spares_the_frontend_phase(tmp_path: Path) -> None:
    root = scratch_repo(tmp_path)
    proof = _status(
        root,
        [
            ("1.1", "PASS", git(root, "rev-parse", "HEAD")),
            ("1.1b", "PASS", git(root, "rev-parse", "HEAD")),
        ],
    )
    assert f"OT_FRONTEND_PROVEN_BY={proof} scripts/release/release.sh test" in _dry_2a(root)


@pytest.mark.parametrize(
    "row",
    [("1.1b", "FAIL", "HEAD"), ("1.1b", "PASS", "0" * 40), ("1.1", "PASS", "HEAD")],
    ids=["1.1b-failed", "another-commit", "only-1.1"],
)
def test_without_a_1_1b_pass_on_this_commit_2a_keeps_the_full_gate(
    tmp_path: Path, row: tuple[str, str, str]
) -> None:
    root = scratch_repo(tmp_path)
    leg, verdict, commit = row
    _status(root, [(leg, verdict, git(root, "rev-parse", "HEAD") if commit == "HEAD" else commit)])
    line = _dry_2a(root)
    assert "OT_FRONTEND_PROVEN_BY" not in line
    assert line.endswith("scripts/release/release.sh test \"$(tr -d '[:space:]' < VERSION)\"")


def test_a_dirty_tree_never_uses_the_proof_and_is_recorded_as_dirty(tmp_path: Path) -> None:
    """The row's commit matches HEAD, but the tree under test is not that commit."""
    root = scratch_repo(tmp_path, {_ROUTE_CMD: "true"})
    head = git(root, "rev-parse", "HEAD")
    _status(root, [("1.1b", "PASS", head)])
    (root / "scratch.txt").write_text("uncommitted\n")
    assert "OT_FRONTEND_PROVEN_BY" not in _dry_2a(root)
    done = run_matrix(root, "--only", "1.8")
    assert done.returncode == 0, done.stderr
    newest = sorted((root / ".test-matrix").glob("*/status.tsv"))[-1]
    assert newest.read_text().split("\t")[:3] == ["1.8", "PASS", f"{head}-dirty"]


def _frontend_proven_by(root: Path, status: Path) -> int:
    body = subprocess.run(
        ["sed", "-n", "/^frontend_proven_by()/,/^}/p", str(TEST_STAGE)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert body.strip(), "frontend_proven_by() not found in 60-test.sh"
    done = subprocess.run(
        ["bash", "-c", f'{body}\nfrontend_proven_by "$1"', "_", str(status)],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done.returncode


def test_the_test_stage_rechecks_the_proof_it_is_handed(tmp_path: Path) -> None:
    root = scratch_repo(tmp_path)
    head = git(root, "rev-parse", "HEAD")
    good = _status(root, [("1.1b", "PASS", head)])
    assert _frontend_proven_by(root, good) == 0
    stale = tmp_path / "stale.tsv"
    stale.write_text(f"1.1b\tPASS\t{'0' * 40}\t5\n1.1b\tFAIL\t{head}\t5\n")
    assert _frontend_proven_by(root, stale) == 1
    assert _frontend_proven_by(root, tmp_path / "missing.tsv") == 1
    (root / "scratch.txt").write_text("uncommitted\n")
    assert _frontend_proven_by(root, good) == 1, "a dirty tree is not the commit 1.1b passed on"


def test_the_spared_gate_drops_only_the_frontend_phase() -> None:
    code = TEST_STAGE.read_text(encoding="utf-8")
    arrays = re.findall(r"^\s*GATE_ARGS=\((.*)\)$", code, re.MULTILINE)
    assert len(arrays) == 2, arrays
    full, spared = (set(a.split()) for a in arrays)
    assert full - spared == {"--frontend-only"} and spared < full
