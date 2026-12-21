"""The engine Rust gates leave leg 1.1b for their own stage-1 legs, run in the background (H-3).

Three legs, ``1.1e-lint`` (clippy, check, patched, deny), ``1.1e-test`` and ``1.1e-doc``, each in a
cargo target dir of its own (``test_engine_arm_target_dirs.py``), so they overlap instead of one
leg running the six arms back to back (test-speedup plan, item 2).

CI already splits them: the pre-commit workflow SKIPs ``ENGINE_GATE_HOOKS`` and engine.yml runs
each arm through ``scripts/engine/engine-cargo-hook.sh``. Leg 1.1b does the same (``SKIP``, read
from the workflow, https://pre-commit.com/#temporarily-disabling-hooks) and leg 1.1e runs the
push-stage arms, started first and collected with bash ``wait <pid>`` (GNU Bash manual, "Job
Control Builtins"), so the engine compile overlaps the other stage-1 legs.

The partition test is the deciding check: every push-stage hook id runs exactly once across 1.1b,
1.1e and 1.11 (the chart gate hook ``helm-static`` runs the script leg 1.11 runs, so 1.1b skips
``CHART_GATE_HOOKS`` as CI does), whatever is added to the config or the workflow later.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit.tooling._matrix_scratch import MATRIX
from tests.unit.tooling._matrix_scratch import REPO
from tests.unit.tooling._matrix_scratch import run_matrix
from tests.unit.tooling._matrix_scratch import scratch_repo

pytestmark = pytest.mark.unit

CONFIG = REPO / ".pre-commit-config.yaml"
WORKFLOW = REPO / ".github" / "workflows" / "pre-commit.yml"
ENGINE_HOOK = "scripts/engine/engine-cargo-hook.sh"
ENGINE_LEGS = ("1.1e-lint", "1.1e-test", "1.1e-doc")
# The six push-stage arms leg 1.1e ran before the split; every one must still run, once.
PUSH_ARMS = {"clippy", "check", "patched", "test", "doc", "deny"}


def _yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), path
    return data


def _hooks() -> list[dict[str, Any]]:
    config = _yaml(CONFIG)
    default = config.get("default_stages", ["pre-commit"])
    hooks = [hook for repo in config["repos"] for hook in repo["hooks"]]
    for hook in hooks:
        hook.setdefault("stages", default)
    return hooks


def _legs() -> dict[str, str]:
    block = re.search(r"^LEGS=\(\n(.*?)^\)", MATRIX.read_text(), re.DOTALL | re.MULTILINE)
    assert block
    legs = {}
    for line in block.group(1).splitlines():
        entry = re.match(r'^\s*"(.*)"\s*$', line)
        if entry:
            fields = entry.group(1).split("|")
            legs[fields[0]] = fields[3].replace("\\$", "$").replace('\\"', '"')
    return legs


def _arms_of(leg: str) -> list[str]:
    command = _legs()[leg]
    loop = re.search(r"\bfor arm in ([a-z ]+); do " + re.escape(ENGINE_HOOK), command)
    if loop:
        return loop.group(1).split()
    single = re.fullmatch(re.escape(ENGINE_HOOK) + r" ([a-z]+)", command)
    assert single, f"leg {leg} is neither a loop over engine-cargo-hook.sh arms nor one arm"
    return [single.group(1)]


def _arms_of_1_1e() -> list[str]:
    return [arm for leg in ENGINE_LEGS for arm in _arms_of(leg)]


def _matrix_command(source: str, leg: str) -> str:
    """The command text of one LEGS row, as written in the file (for a scratch-repo replacement)."""
    row = re.search(rf'"{re.escape(leg)}\|1\|[^|]*\|([^|]*)\|standard"', source)
    assert row, f"no LEGS row for {leg}"
    return row.group(1)


def test_every_push_stage_hook_runs_exactly_once_across_1_1b_and_1_1e() -> None:
    push = {h["id"] for h in _hooks() if "pre-push" in h["stages"]}
    legs = _legs()
    assert "SKIP=$OT_ENGINE_GATE_HOOKS,$OT_CHART_GATE_HOOKS " in legs["1.1b"]
    assert "--hook-stage pre-push" in legs["1.1b"]
    env = _yaml(WORKFLOW)["env"]
    skipped = set(env["ENGINE_GATE_HOOKS"].split(",")) | set(env["CHART_GATE_HOOKS"].split(","))
    in_1_1b = push - skipped
    in_1_11 = {
        h["id"] for h in _hooks() if "pre-push" in h["stages"] and h.get("entry") == legs["1.11"]
    }
    assert in_1_11 == {"helm-static"}, "leg 1.11 runs exactly the chart gate hook's script"
    assert push & set(env["CHART_GATE_HOOKS"].split(",")) == in_1_11, (
        "a skipped chart hook no leg runs"
    )
    by_arm = {
        h["entry"].split()[1]: h["id"]
        for h in _hooks()
        if h.get("entry", "").startswith(ENGINE_HOOK) and "pre-push" in h["stages"]
    }
    arms = _arms_of_1_1e()
    assert len(arms) == len(set(arms)), f"an arm runs twice across the 1.1e legs: {arms}"
    unknown = set(arms) - set(by_arm)
    assert not unknown, f"the 1.1e legs run arms that are no push-stage hook: {unknown}"
    in_1_1e = {by_arm[arm] for arm in arms}
    assert not in_1_1b & in_1_1e, f"hooks run in both legs: {in_1_1b & in_1_1e}"
    assert not (in_1_1b | in_1_1e) & in_1_11, "a chart hook runs in 1.11 and again"
    assert in_1_1b | in_1_1e | in_1_11 == push, (
        f"push-stage hooks no leg runs: {push - in_1_1b - in_1_1e - in_1_11}"
    )


def test_the_split_keeps_every_arm_leg_1_1e_ran() -> None:
    """CONTROL for "nothing dropped": the three legs together run exactly the six former arms,
    each in the one leg the split gave it."""
    assert sorted(_arms_of_1_1e()) == sorted(PUSH_ARMS)
    assert _arms_of("1.1e-test") == ["test"] and _arms_of("1.1e-doc") == ["doc"]
    assert set(_arms_of("1.1e-lint")) == {"clippy", "check", "patched", "deny"}
    assert "1.1e" not in _legs(), "the unsplit leg 1.1e is back beside its three parts"


def test_the_skip_list_is_read_from_the_workflow_not_spelled() -> None:
    source = MATRIX.read_text(encoding="utf-8")
    assert "sed -n 's/^  ENGINE_GATE_HOOKS: //p' .github/workflows/pre-commit.yml" in source
    assert "export OT_ENGINE_GATE_HOOKS" in source


def test_the_commit_stage_engine_hooks_stay_in_leg_1_1() -> None:
    """CONTROL: fmt, shear and kernels run at the commit stage; leg 1.1 must not skip them."""
    commit = {
        h["id"]
        for h in _hooks()
        if h.get("entry", "").startswith(ENGINE_HOOK) and "pre-commit" in h["stages"]
    }
    assert commit, "no commit-stage engine hook found"
    superseded = set(_yaml(WORKFLOW)["env"]["SUPERSEDED_COMMIT_HOOKS"].split(","))
    assert not commit & superseded
    assert "SKIP=$OT_SUPERSEDED_COMMIT_HOOKS " in _legs()["1.1"]


def test_stage_1_starts_the_engine_leg_first_and_runs_it_once() -> None:
    proc = subprocess.run(
        [str(MATRIX), "--dry-run", "1"], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    ids = re.findall(r"^\[dry-run\] (\S+) ", proc.stderr, re.MULTILINE)
    assert sorted(ids[:3]) == sorted(ENGINE_LEGS), ids
    assert all(ids.count(leg) == 1 for leg in ENGINE_LEGS), ids


def test_the_engine_leg_overlaps_the_other_stage_1_legs(tmp_path: Path) -> None:
    """Each of the two legs waits for a file only the other one writes, so both pass only when they
    run at the same time; serially, the first would time out and fail. The three engine legs
    chain the same way: test waits for lint's start, doc for test's file, so no serial order
    passes."""
    legs = _legs()
    bg = (
        "touch bg-started; for i in {1..40}; do test -f fg-done && exit 0; sleep 0.25; done; exit 1"
    )
    fg = "for i in {1..40}; do test -f bg-started && touch fg-done && exit 0; sleep 0.25; done; exit 1"
    source = MATRIX.read_text(encoding="utf-8")
    cmd = {leg: _matrix_command(source, leg) for leg in ENGINE_LEGS}

    def ring(wait: str, mine: str) -> str:
        return f"for i in {{1..40}}; do test -f {wait} && touch {mine} && exit 0; sleep 0.25; done; exit 1"

    root = scratch_repo(
        tmp_path,
        {
            cmd["1.1e-lint"]: bg,
            cmd["1.1e-test"]: ring("bg-started", "test-done"),
            cmd["1.1e-doc"]: ring("test-done", "doc-done"),
            "backend/venv/bin/python3 scripts/guards/audit-route-coverage.py --json": fg,
        },
    )
    done = run_matrix(root, "1")
    rows = [
        line.split("\t")
        for line in next((root / ".test-matrix").glob("*/status.tsv")).read_text().splitlines()
    ]
    verdicts = {r[0]: r[1] for r in rows}
    assert sorted(verdicts) == sorted(i for i in legs if i.startswith("1.")), rows
    assert len(rows) == len(verdicts), f"a leg is recorded twice: {rows}"
    assert all(verdicts[leg] == "PASS" for leg in (*ENGINE_LEGS, "1.8")), (rows, done.stderr)
    assert "→ 1.1e-lint" in done.stderr, "the background leg's notes were not replayed"


def test_an_interrupt_stops_the_background_leg_with_sigterm_and_waits(tmp_path: Path) -> None:
    """Ctrl-C (SIGINT to the dispatcher) while 1.1e runs: the dispatcher sends SIGTERM to the
    background leg's process group, waits for it, and exits as an operator abort (4). The sleeper
    records the TERM and its pid; afterwards that pid is gone. Never SIGKILL.

    The sleeper's handler takes a second before it writes, as a slow handler on a busy host does:
    a dispatcher that waits only for the group leader (which dies at once) exits first, every time,
    instead of only under load (D-067)."""
    import os
    import signal
    import time

    source = MATRIX.read_text(encoding="utf-8")
    sleeper = (
        "echo $$ > bg.pid; trap 'sleep 1; echo term > got-term; exit 143' TERM; touch bg-started; "
        "sleep 60 & wait"
    )
    # The lint leg is the sleeper; the other two engine legs end at once.
    root = scratch_repo(
        tmp_path,
        {
            _matrix_command(source, "1.1e-lint"): sleeper,
            _matrix_command(source, "1.1e-test"): "true",
            _matrix_command(source, "1.1e-doc"): "true",
        },
    )
    proc = subprocess.Popen(
        ["bash", "scripts/test/test-matrix.sh", "1"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    foreground = [i for i in _legs() if i.startswith("1.") and i not in ENGINE_LEGS]
    background_done = ["1.1e-test", "1.1e-doc"]
    try:
        # Ready when the sleeper runs and every foreground leg has its status line: the
        # dispatcher is then waiting for the background leg, which is what the interrupt is for.
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            rows = [
                line.split("\t")[0]
                for f in (root / ".test-matrix").glob("*/status.tsv")
                for line in f.read_text().splitlines()
            ]
            if (root / "bg-started").exists() and sorted(rows) == sorted(
                foreground + background_done
            ):
                break
            time.sleep(0.2)
        else:
            pytest.fail("the background leg or the foreground legs never started")
        os.kill(proc.pid, signal.SIGINT)
        _, err = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=10)
    assert proc.returncode == 4, err
    assert (root / "got-term").read_text().strip() == "term", err
    pid = int((root / "bg.pid").read_text())
    assert not Path(f"/proc/{pid}").exists(), "the background leg outlived the dispatcher"
    assert "SIGTERM" in err
