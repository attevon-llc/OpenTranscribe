"""scripts/pipeline/model.py: the leg table loader refuses every malformed table, naming the fault."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load
from tests.unit.tooling._pipeline_pkg import write_table

model = load("model")

GOOD = """
[[leg]]
id = "a"
command = "true"
modes = ["check"]
expected_s = 1
timeout_s = 10

[[leg]]
id = "b"
command = "echo {version}"
modes = ["check"]
deps = ["a"]
expected_s = 1
timeout_s = 10
"""


def _row(leg_id: str, extra: str = "", modes: str = '["check"]') -> str:
    return (
        f'\n[[leg]]\nid = "{leg_id}"\ncommand = "echo {leg_id}"\nmodes = {modes}\n'
        f"expected_s = 1\ntimeout_s = 10\n{extra}\n"
    )


def test_the_shipped_table_is_valid() -> None:
    table = model.load(PIPELINE / "legs.toml")
    assert {"prep", "round"} <= {m for leg in table.legs.values() for m in leg.modes}
    assert table.tracks["A"].cores == tuple(range(16))


def test_a_good_table_loads_with_its_deps(tmp_path: Path) -> None:
    table = model.load(write_table(tmp_path / "legs.toml", GOOD))
    assert table.legs["b"].deps == ("a",)
    assert table.closure(["b"]) == ["a", "b"]


@pytest.mark.parametrize(
    ("legs", "message"),
    [
        (_row("a", 'deps = ["b"]') + _row("b", 'deps = ["a"]'), "dependency cycle"),
        (_row("a", 'deps = ["nope"]'), "unknown dependency 'nope'"),
        (_row("a") + _row("a"), "duplicate leg ids: a"),
        (_row("a", 'resources = ["gpu3"]'), "unknown resource 'gpu3'"),
        (_row("a", 'resources = ["gpu", "gpu:2"]'), "name one GPU resource"),
        (_row("a", 'resources = ["gpu2"]'), "unknown resource 'gpu2'"),
        (_row("a", 'resources = ["gpu:0"]'), "unknown resource 'gpu:0'"),
        (_row("a", 'after = ["ghost"]'), "unknown after leg 'ghost'"),
        (_row("a", 'after = ["b"]') + _row("b", 'deps = ["a"]'), "dependency cycle"),
        (_row("a", 'track = "A"\ncpu = 5'), "cpu 5 exceeds track A (4)"),
        (_row("a", 'track = "Z"'), "unknown track 'Z'"),
        (_row("a", 'contract = "loose"'), "contract 'loose'"),
        (_row("a", 'inputs = "L2"'), "inputs L2 needs input_globs"),
        (
            _row("a", "expected_s = 20", modes='["check"]').replace("expected_s = 1\n", ""),
            "expected_s <= timeout_s",
        ),
        (_row("a", modes='["nightly"]'), "unknown mode 'nightly'"),
        (
            _row("a", modes='["prep"]') + _row("b", 'deps = ["a"]', modes='["check"]'),
            "dependency a is not in mode check",
        ),
        (_row("a").replace("echo a", "echo {branch}"), "unknown placeholder {branch}"),
        (_row("a", 'proof_env = { X = "ghost" }'), "proof_env names unknown leg 'ghost'"),
        (_row("a", 'group = "pre-merge"'), "group 'pre-merge' is not one of"),
        (_row("a", 'group = "pre-push"'), "needs a command, or a group (and then no command)"),
    ],
)
def test_a_bad_table_is_refused_with_the_reason(tmp_path: Path, legs: str, message: str) -> None:
    with pytest.raises(model.TableError, match=re.escape(message)):
        model.load(write_table(tmp_path / "legs.toml", legs))


def test_placeholders_are_shell_quoted() -> None:
    leg = model.Leg("x", "", "release.sh test {version}", ("check",), 10, 1)
    assert (
        leg.expand({"version": "1.0; rm -rf ~", "head": "h"}) == "release.sh test '1.0; rm -rf ~'"
    )


def test_duplicate_command_lines_are_found_after_expansion() -> None:
    one = model.Leg("one", "", "x {version}", ("check",), 10, 1)
    two = model.Leg("two", "", "x 1.0", ("check",), 10, 1)
    found = model.duplicate_commands([one, two], {"version": "1.0", "head": "h"})
    assert found == ["legs one and two both run: x 1.0"]


def test_core_lists_use_taskset_syntax() -> None:
    assert model.parse_cores("0-2,5") == (0, 1, 2, 5)
    with pytest.raises(model.TableError):
        model.parse_cores("0-")


def test_a_group_leg_gets_one_shard_per_hook_of_its_stage(tmp_path: Path) -> None:
    hooks = load("hooks")
    legs = (
        '\n[[leg]]\nid = "g"\ngroup = "pre-push"\nmodes = ["prep"]\nexpected_s = 1\ntimeout_s = 1\n'
    )
    wide = '[tracks]\nA = { cores = "0-15", pin = false }\n'
    table = model.load(write_table(tmp_path / "legs.toml", legs, wide))
    shards = [h.leg_id for h in hooks.hook_legs("pre-push")]
    assert list(table.legs["g"].deps) == shards
    first = table.legs[shards[0]]
    assert first.modes == ("prep",)
    assert first.command.startswith("env OT_PRECOMMIT_LOCK=.test-matrix/pipeline/locks/")
    assert model.duplicate_commands(list(table.legs.values()), {"version": "1", "head": "h"}) == []


def test_the_shipped_table_holds_release_gate_only_on_preflight_and_verify() -> None:
    """Siblings of one run share OT_PIPELINE_RUN_ID, which the competitor check accepts."""
    table = model.load(PIPELINE / "legs.toml")
    gated = sorted(leg.id for leg in table.legs.values() if "release-gate" in leg.resources)
    assert gated == ["preflight", "verify"]
    assert table.legs["2b"].gpu_slots == 2
    assert table.legs["test"].sharded


def test_gpu_resources_name_their_slot_count() -> None:
    def leg(*resources: str) -> Any:
        return model.Leg("x", "", "true", ("check",), 10, 1, resources=resources)

    assert [leg(*r).gpu_slots for r in ((), ("gpu",), ("gpu:3",), ("gpu:shards",))] == [0, 1, 3, 4]
    assert leg("gpu:2", "stock", "ports:a-1").singletons == ("stock", "ports:a-1")


def test_scan_and_the_dependency_audit_never_reuse_a_pass_across_days() -> None:
    """D-014: advisory databases change daily; test-matrix.sh never reuses leg 1.9 either."""
    table = model.load(PIPELINE / "legs.toml")
    assert table.legs["scan"].env_class == "scan"
    assert table.legs["scan"].cacheable
    assert not table.legs["1.9"].cacheable


def test_the_release_test_leg_reads_the_frontend_proof_without_waiting_for_it() -> None:
    """Item 1 (D-016 revisited): 60-test.sh waits for 1.1b's row at its frontend step, not at start."""
    leg = model.load(PIPELINE / "legs.toml").legs["test"]
    assert leg.proof_env == {"OT_FRONTEND_PROVEN_BY": "1.1b"}
    assert "1.1b" not in leg.order_deps, "an ordering on 1.1b delays the whole leg by ~14 min"


def _tracked(prefix: str) -> list[str]:
    done = subprocess.run(
        ["git", "ls-files", "--", prefix],
        cwd=PIPELINE.parents[1],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout.splitlines()


def test_the_dev_frontend_image_key_covers_its_whole_build_context() -> None:
    """D-017: Dockerfile.dev runs ``COPY . .`` from frontend/, so any frontend file is an input."""
    impact = load("impact")
    leg = model.load(PIPELINE / "legs.toml").legs["frontend-dev-nonroot"]
    files = _tracked("frontend")
    assert len(files) > 100, "the control: the frontend tree is listed"
    missed = [f for f in files if not any(impact.matches(f, g) for g in leg.input_globs)]
    assert missed == [], missed[:5]


def test_legs_that_read_the_host_or_an_untracked_env_never_reuse_a_stale_pass() -> None:
    """D-017: 1.11 runs pinned images (docker), 1.6 reads the untracked ``.env``."""
    table = model.load(PIPELINE / "legs.toml")
    assert table.legs["1.11"].env_class == "stack"
    assert not table.legs["1.6"].cacheable


def test_every_declared_input_glob_of_the_real_table_matches_a_tracked_file() -> None:
    """D-019: ``prep`` died on its first key because ``rust-toolchain*`` matched no file.

    The key computation refuses a glob that matches nothing; this runs that same check on the
    shipped table, so a typo or a moved file fails here and not on the first leg of a run.
    """
    cache = load("cache")
    repo = PIPELINE.parents[1]
    table = model.load(PIPELINE / "legs.toml")
    l2 = [leg for leg in table.legs.values() if leg.inputs == "L2"]
    digests = {leg.id: cache.l2_digest(repo, leg.input_globs) for leg in l2}
    assert len(digests) >= 2, "the control: the table has L2 legs"
    assert all(re.fullmatch(r"[0-9a-f]{64}", d) for d in digests.values()), digests
    closure_globs = {
        g for leg in table.legs.values() for g in re.findall(r'--glob="([^"]+)"', leg.command)
    }
    assert re.fullmatch(r"[0-9a-f]{64}", cache.l2_digest(repo, sorted(closure_globs)))
