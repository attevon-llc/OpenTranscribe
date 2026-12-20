"""scripts/dev/safe-precommit.sh when many hook legs start in the same second (defect D-023).

``ot-pipeline`` runs one ``safe-precommit.sh run <hook>`` per hook leg, each on its own
``OT_PRECOMMIT_LOCK``, and admits a dozen of them at once when a wide leg ends. Three prep runs
had one such leg end BLOCKED (exit 3) after 0 s with an EMPTY log. Two faults made that so:

* the wrapper's ``mutation_verify_in_progress`` probed each ``.mutation/.verify-*.lock`` with an
  EXCLUSIVE ``flock -n``, so two wrappers probing at the same instant each saw the other's probe
  as "a mutation --verify run holds this lock" and refused;
* the probe's ``exec {fd}<>"$lock" 2>/dev/null`` redirected the shell's own stderr to
  /dev/null for good, so the refusal message never reached the leg log.

``SAFE_PRECOMMIT_DRY_RUN=1`` makes the wrapper stop after its guards, so no pre-commit runs.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
from pathlib import Path

import pytest

from tests.unit.tooling._pipeline_pkg import ROOT

WRAPPER = ROOT / "scripts" / "dev" / "safe-precommit.sh"
PARALLEL = 16


def _env(tmp_path: Path, lock: str) -> dict[str, str]:
    mutation = tmp_path / "mutation"
    mutation.mkdir(exist_ok=True)
    return {
        **os.environ,
        "OT_MUTATION_OUT_DIR": str(mutation),
        "OT_PRECOMMIT_LOCK": str(tmp_path / lock),
        "SAFE_PRECOMMIT_DRY_RUN": "1",
    }


def _verify_locks(tmp_path: Path) -> list[Path]:
    """The lock files ``mutation-verify.sh`` leaves behind after every clean run."""
    mutation = tmp_path / "mutation"
    mutation.mkdir(exist_ok=True)
    files = [mutation / f".verify-{name}.lock" for name in ("lockout", "session", "spans")]
    for lock in files:
        lock.touch()
    return files


def test_parallel_wrappers_do_not_refuse_each_other_over_the_verify_probe(tmp_path: Path) -> None:
    _verify_locks(tmp_path)
    rounds = 3
    refused: list[tuple[int, str]] = []
    for r in range(rounds):
        procs = [
            subprocess.Popen(
                [str(WRAPPER), "run", "hook", "--all-files"],
                env=_env(tmp_path, f"leg-{r}-{i}.lock"),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for i in range(PARALLEL)
        ]
        for p in procs:
            out, _ = p.communicate(timeout=60)
            if p.returncode != 0:
                refused.append((p.returncode, out))
    assert not refused, (
        f"{len(refused)} of {rounds * PARALLEL} parallel wrappers refused: {refused[:2]}"
    )


def test_a_really_held_verify_lock_still_refuses_and_says_so(tmp_path: Path) -> None:
    held = _verify_locks(tmp_path)[0]
    with held.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)  # what mutation-verify.sh's `flock 9` takes
        done = subprocess.run(
            [str(WRAPPER), "run", "hook"],
            env=_env(tmp_path, "leg.lock"),
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert done.returncode == 3
    assert ".verify-lockout.lock" in done.stderr


@pytest.mark.parametrize("with_verify_locks", [True, False])
def test_a_held_precommit_lock_refuses_with_the_reason_in_the_output(
    tmp_path: Path, with_verify_locks: bool
) -> None:
    if with_verify_locks:
        _verify_locks(tmp_path)
    lock = tmp_path / "leg.lock"
    with lock.open("w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        done = subprocess.run(
            [str(WRAPPER), "run", "hook"],
            env=_env(tmp_path, "leg.lock"),
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert done.returncode == 3
    assert "another pre-commit run already holds" in done.stderr
