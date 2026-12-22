"""scripts/pipeline/legs.toml stays in step with scripts/test/test-matrix.sh and the tree.

The pipeline runs the test-matrix legs itself (one subprocess each, in parallel), so its leg table
must name every matrix leg, run a stage-1 leg with test-matrix's exact command (legs 1.1 and 1.1b
are groups of one leg per hook, whose partition test_pipeline_hooks.py proves), and invoke only
scripts that exist. Each failure names the leg to fix.
"""

from __future__ import annotations

import functools
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load

model = load("model")


@functools.cache
def _matrix() -> dict[str, tuple[str, str]]:
    """``test-matrix.sh --list``: leg id -> (stage, command)."""
    out = subprocess.run(
        [str(ROOT / "scripts/test/test-matrix.sh"), "--list"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    legs: dict[str, tuple[str, str]] = {}
    for line in out.splitlines():
        match = re.match(r"\s*(\S+)\s+stage (\d)\s+\[\w+\s*\]\s+(.*)$", line)
        if match:
            legs[match.group(1)] = (match.group(2), match.group(3))
    return legs


def _script_paths(command: str) -> list[str]:
    """The repo paths a command line invokes (``scripts/...``, ``deploy/...``, the venv python)."""
    tokens = shlex.split(command)
    return [
        t for t in tokens if re.match(r"^(?:scripts|deploy|backend/venv/bin)/\S+$", t.rstrip(";"))
    ]


def _table() -> Any:
    return model.load(PIPELINE / "legs.toml")


def test_every_matrix_leg_has_a_pipeline_leg_and_no_other() -> None:
    matrix = set(_matrix())
    assert len(matrix) > 10, "test-matrix.sh --list printed too few legs to compare"
    named = {leg.matrix for leg in _table().legs.values() if leg.matrix}
    assert named == matrix, f"missing: {sorted(matrix - named)}, unknown: {sorted(named - matrix)}"


def test_stage_one_legs_run_the_matrix_command_verbatim() -> None:
    matrix = _matrix()
    stage_one = [
        leg
        for leg in _table().legs.values()
        if leg.matrix and matrix[leg.matrix][0] == "1" and not leg.group
    ]
    assert len(stage_one) >= 6, "too few stage-1 legs found to compare"
    drift = [
        f"leg {leg.id}: legs.toml runs {leg.command!r}, test-matrix.sh runs {matrix[leg.matrix][1]!r}"
        for leg in stage_one
        if not matrix[leg.matrix][1].endswith(leg.command)
    ]
    assert drift == []


def test_every_command_names_an_existing_script() -> None:
    legs = [leg for leg in _table().legs.values() if not leg.group]
    assert len(legs) > 20, "too few legs with a command"
    problems = [
        f"leg {leg.id}: names no repo script" for leg in legs if not _script_paths(leg.command)
    ]
    # The host venv's interpreter is a symlink to a system python: in the gate's container it dangles
    # (the target is not in the image), so it is the host's to provide, not a file of the tree.
    problems += [
        f"leg {leg.id}: {path} does not exist"
        for leg in legs
        for path in _script_paths(leg.command)
        if not path.startswith("backend/venv/bin/") and not (ROOT / path).is_file()
    ]
    assert problems == []


def test_the_hook_groups_wait_for_exactly_the_shards_of_their_stage() -> None:
    hooks = load("hooks")
    table = _table()
    for group, stage in (("1.1", "pre-commit"), ("1.1b", "pre-push")):
        shards = {h.leg_id for h in hooks.hook_legs(stage)}
        assert shards, f"no hook shards for {stage}"
        assert set(table.legs[group].deps) == shards
        for shard in shards:
            assert table.legs[shard].modes == table.legs[group].modes


def test_script_paths_reads_the_invoked_paths_only() -> None:
    command = 'SKIP=$X scripts/dev/a.sh run; for x in y; do deploy/b.sh "$x"; done'
    assert _script_paths(command) == ["scripts/dev/a.sh", "deploy/b.sh"]
    assert Path(ROOT / "scripts/pipeline/legs.toml").is_file()


def test_the_smoke_wrapper_runs_the_matrix_smoke_of_its_leg() -> None:
    matrix = _matrix()
    # llm-real, 2e and speed have no test-matrix row (they are pipeline-only legs), so they are checked
    # by test_pipeline_llm_leg.py, test_pipeline_model_matrix_leg.py and test_smoke_on_built.py
    # instead of against the matrix.
    wrapped = [
        leg
        for leg in _table().legs.values()
        if "smoke-on-built.sh" in leg.command and leg.id not in ("llm-real", "2e", "speed")
    ]
    assert {leg.id for leg in wrapped} == {"2b", "2c", "2d"}
    for leg in wrapped:
        mode = shlex.split(leg.command)[1]
        assert mode == leg.id, f"leg {leg.id} passes mode {mode}"
        dry = subprocess.run(
            [str(ROOT / "scripts/test/smoke-on-built.sh"), mode, "v0", "--dry-run"],
            cwd=ROOT,
            # 2b needs two distinct cards (exit 4 otherwise); a pipeline run exports its own OT_*
            env={
                **{k: v for k, v in os.environ.items() if not k.startswith(("OT_", "RELEASE_"))},
                "OT_PIPELINE_GPU_CARDS": "1 2",
            },
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout.splitlines()
        assert matrix[leg.matrix][1].split()[-1] in dry[1], f"leg {leg.id}: wrong smoke {dry[1]!r}"
