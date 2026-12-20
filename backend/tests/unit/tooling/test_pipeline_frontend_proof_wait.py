"""60-test.sh reads leg 1.1b's frontend proof where it is needed, not before the stage starts.

Speed-up plan item 1: the ``test`` leg no longer waits for leg 1.1b (a ~14 minute delay). The
pipeline hands it ``OT_FRONTEND_PROVEN_BY`` while 1.1b is still running; the stage starts the gate
without the frontend phase and decides that phase after the backend gate: wait (bounded) for 1.1b's
row, skip the phase only for a PASS on this clean commit, otherwise run it. The REAL stage runs here,
every runner stubbed (``_test_stage_scratch``), in a scratch git repository.
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import pytest

from tests.unit.tooling import _test_stage_scratch as scratch

pytestmark = pytest.mark.unit

_PATCH_FROM = 'exit "${STUB_RC:-0}"'
_PATCH_TO = (
    '[[ "$*" == "--frontend-only" ]] && exit "${STUB_FRONTEND_RC:-${STUB_RC:-0}}"\n' + _PATCH_FROM
)
CARDS = {"OT_TEST_SHARDS": "2", "OT_TEST_SHARD_CARDS": "1 2"}
#: A poll interval no other sleep of the stage uses: the `sleep` stub reacts to it alone.
POLL = "0.137"
FAST = {"OT_FRONTEND_PROOF_POLL_S": POLL}
#: Takes the place of `sleep` on the stage's PATH. On the stage's first wait for leg 1.1b it writes the
#: row the test planted (the proof "arrives while the stage waits"), then sleeps like the real one.
_SLEEP_STUB = """#!/bin/bash
if [[ "$1" == "{POLL}" && -s "$LATE_ROW" && ! -e "$LATE_ROW.done" ]]; then
    cat "$LATE_ROW" >>"$STATUS_FILE"
    : >"$LATE_ROW.done"
fi
exec /usr/bin/sleep "$@"
""".replace("{POLL}", POLL)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout.strip()


class Stage:
    """Runs the real stage in a git scratch repo with a status.tsv that fills in over time."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.status = tmp_path / "status.tsv"
        self.at_start: list[tuple[str, str]] = []
        self.later: list[tuple[str, str]] = []
        self.dirty = False

    def _row(self, leg: str, verdict: str, commit: str) -> str:
        return f"{leg}\t{verdict}\t{commit}\t5\n"

    def _prepare(self, root: Path) -> None:
        run_dev = root / "scripts" / "test" / "run-dev-tests.sh"
        text = run_dev.read_text(encoding="utf-8")
        assert _PATCH_FROM in text, "fixture is stale: the run-dev-tests stub moved"
        run_dev.write_text(text.replace(_PATCH_FROM, _PATCH_TO), encoding="utf-8")
        (root / ".gitignore").write_text(".release/\n__pycache__/\n", encoding="utf-8")
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "scratch")
        head = _git(root, "rev-parse", "HEAD")
        self.status.write_text("".join(self._row(leg, v, head) for leg, v in self.at_start))
        late = self.tmp_path / "late-row.tsv"
        late.write_text("".join(self._row(leg, v, head) for v, leg in self.later))
        sleeper = self.tmp_path / "pbin" / "sleep"
        sleeper.write_text(_SLEEP_STUB, encoding="utf-8")
        sleeper.chmod(0o755)
        if self.dirty:
            (root / "uncommitted.txt").write_text("x\n", encoding="utf-8")

    def run(self, env: dict[str, str]) -> tuple[subprocess.CompletedProcess[str], list[str]]:
        original = scratch.scratch_stage

        def patched(tmp_path: Path, stage_text: str | None = None) -> Path:
            root = original(tmp_path, stage_text)
            self._prepare(root)
            return root

        self.monkeypatch.setattr(scratch, "scratch_stage", patched)
        proc, calls, _ = scratch.run_stage(
            self.tmp_path,
            {
                "OT_FRONTEND_PROVEN_BY": str(self.status),
                "STATUS_FILE": str(self.status),
                "LATE_ROW": str(self.tmp_path / "late-row.tsv"),
                **FAST,
                **env,
            },
        )
        return proc, calls


def _frontend_calls(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("run-dev-tests.sh --frontend-only |")]


def _gate_calls(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("run-dev-tests.sh --backend-only")]


@pytest.fixture
def stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Stage:
    return Stage(tmp_path, monkeypatch)


# -- one stack ---------------------------------------------------------------------------------


def test_a_proof_that_arrives_while_the_stage_waits_spares_the_frontend_phase(stage: Stage) -> None:
    stage.later = [("PASS", "1.1b")]
    proc, calls = stage.run({})
    assert proc.returncode == 0, proc.stderr
    assert _frontend_calls(calls) == [], "1.1b passed on this commit: not repeated"
    [gate] = _gate_calls(calls)
    assert "--frontend-only" not in gate, "the gate started without waiting for 1.1b"
    assert "frontend phase not repeated: leg 1.1b PASS on" in proc.stderr


def test_a_red_1_1b_makes_the_stage_run_the_frontend_phase_itself(stage: Stage) -> None:
    stage.later = [("FAIL", "1.1b")]
    proc, calls = stage.run({})
    assert proc.returncode == 0, proc.stderr
    assert len(_frontend_calls(calls)) == 1, "never skipped without a PASS"
    assert "frontend phase run here" in proc.stderr


def test_a_1_1b_that_never_ends_costs_the_wait_and_then_the_check(stage: Stage) -> None:
    proc, calls = stage.run({"OT_FRONTEND_PROOF_WAIT_S": "1"})
    assert proc.returncode == 0, proc.stderr
    assert len(_frontend_calls(calls)) == 1
    assert "has no row in" in proc.stderr


def test_a_frontend_phase_that_fails_fails_the_integration_gate(stage: Stage) -> None:
    stage.later = [("FAIL", "1.1b")]
    proc, calls = stage.run({"STUB_FRONTEND_RC": "1"})
    assert proc.returncode == 1, proc.stderr
    assert len(_frontend_calls(calls)) == 1
    assert "integration-gate" in proc.stderr


def test_a_proof_already_there_is_used_without_waiting(stage: Stage) -> None:
    stage.at_start = [("1.1b", "PASS")]
    started = time.monotonic()
    proc, calls = stage.run({"OT_FRONTEND_PROOF_WAIT_S": "600"})
    assert proc.returncode == 0, proc.stderr
    assert _frontend_calls(calls) == [] and time.monotonic() - started < 120


def test_a_dirty_tree_never_uses_the_proof_and_runs_the_whole_gate_at_once(stage: Stage) -> None:
    stage.at_start = [("1.1b", "PASS")]
    stage.dirty = True
    proc, calls = stage.run({})
    assert proc.returncode == 0, proc.stderr
    [gate] = _gate_calls(calls)
    assert "--frontend-only" in gate, "no deferral and no skip on a tree 1.1b did not test"
    assert _frontend_calls(calls) == []


# -- shards ------------------------------------------------------------------------------------


def test_sharded_stage_decides_the_frontend_phase_after_the_backend_gate(stage: Stage) -> None:
    stage.later = [("PASS", "1.1b")]
    proc, calls = stage.run(CARDS)
    assert proc.returncode == 0, proc.stderr
    assert _frontend_calls(calls) == []
    assert not any("--frontend-only" in c and "--backend-only" in c for c in calls)
    log = stage.tmp_path / "repo" / ".release" / "v9.9.9" / "shards" / "s1" / "shard.log"
    assert "frontend phase not repeated: leg 1.1b PASS on" in log.read_text()


def test_sharded_stage_runs_the_frontend_phase_once_when_1_1b_is_red(stage: Stage) -> None:
    stage.later = [("FAIL", "1.1b")]
    proc, calls = stage.run(CARDS)
    assert proc.returncode == 0, proc.stderr
    assert len(_frontend_calls(calls)) == 1, "once, on the shard that ran the backend gate"


def test_sharded_stage_fails_when_the_frontend_phase_fails(stage: Stage) -> None:
    stage.later = [("FAIL", "1.1b")]
    proc, calls = stage.run({**CARDS, "STUB_FRONTEND_RC": "1"})
    assert proc.returncode == 1, proc.stderr
    assert len(_frontend_calls(calls)) == 1
    assert "shard 1 frontend" in proc.stderr
