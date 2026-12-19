"""The fresh-stack guards stay exact when the release ``test`` stage runs on several stacks.

``scripts/release/fresh-stack-lib.sh`` refuses a second gate process and a second ``otfresh-*``
stack, because a rival on the same host made a gate's results meaningless. Sharded ``test``
(``OT_TEST_SHARDS=k``) and the pipeline runner start sibling stacks and gate processes on purpose,
so the guard accepts exactly those that carry this run's ``OT_PIPELINE_RUN_ID`` (a process
environment, a stack claim file) and still refuses everything else.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]
LIB = REPO_ROOT / "scripts" / "release" / "fresh-stack-lib.sh"
CHECK = "fresh_stack_check_no_competitors rel-x-s1"
RIVAL = "/bin/bash ./scripts/release/60-test.sh 0.8.0"


def _run(tmp_path: Path, script: str, stubs: dict[str, str], env: dict[str, str]):
    """Run a lib function with stubbed ``ps``/``docker`` and a fake /proc; returns (rc, stderr)."""
    bindir = tmp_path / "pbin"
    bindir.mkdir(exist_ok=True)
    for cmd, body in stubs.items():
        (bindir / cmd).write_text("#!/bin/bash\n" + body + "\n")
        (bindir / cmd).chmod(0o755)
    base = {k: v for k, v in os.environ.items() if not k.startswith(("OT_", "FRESH_STACK_"))}
    full = {
        **base,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "REPO_ROOT": str(REPO_ROOT),
        "FRESH_STACK_PROC_ROOT": str(tmp_path / "proc"),
        "FRESH_STACK_CLAIMS_DIR": str(tmp_path / "claims"),
        **env,
    }
    proc = subprocess.run(
        ["bash", "-c", f"source {LIB}\n{script}"],
        capture_output=True,
        text=True,
        env=full,
        timeout=60,
        check=False,
    )
    return proc.returncode, proc.stderr


def _proc(tmp_path: Path, pid: int, **environ: str) -> None:
    d = tmp_path / "proc" / str(pid)
    d.mkdir(parents=True)
    (d / "environ").write_bytes(b"".join(f"{k}={v}\0".encode() for k, v in environ.items()))


def _ps(pid: int, args: str) -> str:
    return f'echo "  {pid}     1 {args}"'


def test_a_gate_process_of_this_run_is_a_sibling(tmp_path: Path) -> None:
    _proc(tmp_path, 4242, OT_PIPELINE_RUN_ID="run-a", HOME="/h")
    stubs = {"ps": _ps(4242, RIVAL), "docker": "true"}
    rc, err = _run(tmp_path, CHECK, stubs, {"OT_PIPELINE_RUN_ID": "run-a"})
    assert rc == 0, err


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("run-b", "run-a"),  # another pipeline run
        (None, "run-a"),  # a gate started by hand
        ("run-a", None),  # this caller is not in a run: nothing is a sibling
        ("run-a-2", "run-a"),  # a prefix is not an identity
    ],
)
def test_a_foreign_gate_process_is_still_refused(
    tmp_path: Path, theirs: str | None, ours: str | None
) -> None:
    _proc(tmp_path, 4242, **({"OT_PIPELINE_RUN_ID": theirs} if theirs else {"HOME": "/h"}))
    env = {"OT_PIPELINE_RUN_ID": ours} if ours else {}
    rc, err = _run(tmp_path, CHECK, {"ps": _ps(4242, RIVAL), "docker": "true"}, env)
    assert rc == 1 and "4242" in err, err


def test_an_unreadable_process_environment_is_a_rival(tmp_path: Path) -> None:
    """Another user's process (no readable environ) proves nothing: refused."""
    rc, err = _run(
        tmp_path, CHECK, {"ps": _ps(4242, RIVAL), "docker": "true"}, {"OT_PIPELINE_RUN_ID": "a"}
    )
    assert rc == 1 and "4242" in err


def _docker(*projects: str) -> str:
    return "; ".join(f"echo {p}" for p in projects)


def test_a_claimed_sibling_stack_is_accepted_and_others_refused(tmp_path: Path) -> None:
    env = {"OT_PIPELINE_RUN_ID": "run-a"}
    claim = "fresh_stack_claim rel-x-s2 && "
    stubs = {"ps": _ps(1, "/sbin/init"), "docker": _docker("otfresh-rel-x-s1", "otfresh-rel-x-s2")}
    assert _run(tmp_path, claim + CHECK, stubs, env)[0] == 0
    # The same claim does not cover a stack of the same name family it did not claim.
    stubs["docker"] = _docker("otfresh-rel-x-s2", "otfresh-rel-x-s3")
    rc, err = _run(tmp_path, CHECK, stubs, env)
    assert rc == 1 and "otfresh-rel-x-s3" in err and "otfresh-rel-x-s2" not in err


def test_a_claim_of_another_run_or_without_a_run_id_is_not_a_sibling(tmp_path: Path) -> None:
    stubs = {"ps": _ps(1, "/sbin/init"), "docker": _docker("otfresh-rel-x-s2")}
    made = _run(tmp_path, "fresh_stack_claim rel-x-s2", stubs, {"OT_PIPELINE_RUN_ID": "run-b"})
    assert made[0] == 0
    for env in ({"OT_PIPELINE_RUN_ID": "run-a"}, {}):
        rc, err = _run(tmp_path, CHECK, stubs, env)
        assert rc == 1 and "otfresh-rel-x-s2" in err, env


def test_teardown_drops_the_claim(tmp_path: Path) -> None:
    stubs = {"docker": "true", "opentr.sh": "true"}
    env = {"OT_PIPELINE_RUN_ID": "run-a"}
    script = (
        "fresh_stack_claim rel-x-s2 && fresh_stack_is_sibling otfresh-rel-x-s2 && "
        "REPO_ROOT=$(mktemp -d) && cp $(command -v opentr.sh) $REPO_ROOT/opentr.sh && "
        "fresh_stack_teardown rel-x-s2 && ! fresh_stack_is_sibling otfresh-rel-x-s2"
    )
    rc, err = _run(tmp_path, script, stubs, env)
    assert rc == 0, err
    assert not list((tmp_path / "claims").glob("*.run-id"))


def test_without_a_run_id_nothing_is_claimed(tmp_path: Path) -> None:
    """k=1 outside a pipeline run behaves exactly as before: no claim file is written."""
    assert _run(tmp_path, "fresh_stack_claim rel-x", {}, {})[0] == 0
    assert not (tmp_path / "claims").exists()
