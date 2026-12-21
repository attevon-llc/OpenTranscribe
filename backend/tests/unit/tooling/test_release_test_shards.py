"""The release ``test`` stage on several stacks (``OT_TEST_SHARDS``), and unchanged on one.

``OT_TEST_SHARDS=1`` (the default) must run exactly what it ran before sharding existed: the golden
below is the call log of ``60-test.sh`` at 7ec0f80482, taken with the same stubs. ``2`` and ``4``
split the work so that every test runs on exactly one shard, each shard on its own port block and
GPU slot, and the stage fails when the shards' manifests overlap or leave a gap.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.tooling._test_stage_scratch import run_stage

pytestmark = pytest.mark.unit

_ENV = (
    "FRESH_STACK_DEFER_FIRST_RUN=1 ENGINE_GPU_DEVICE_ID= OT_ENGINE__GPU__VRAM_BUDGET_MB= "
    "OT_ENGINE_GPU_PROFILE= ENGINE_RESERVED_EXTERNAL_MB= "
    "GATE_PHASES= GATE_LIVE_SPLIT= "
    "E2E_PHASES= E2E_SPLIT="
)
_ON = "COMPOSE_PROJECT_NAME=otfresh-rel-9-9-9 E2E_FRONTEND_URL=http://localhost:5573 "
_FLAGS = "OT_GATE_START_FLAGS=--local-images v9.9.9 "
GOLDEN = [
    f"opentr.sh fresh-destroy rel-9-9-9 --yes --keep-images | COMPOSE_PROJECT_NAME= E2E_FRONTEND_URL= {_FLAGS}{_ENV}",
    "opentr.sh start dev --fresh rel-9-9-9 --port-offset 400 --with-mock-llm --with-mock-asr "
    f"--local-images v9.9.9 | {_ON}{_FLAGS}{_ENV}",
    f"run-e2e-first-run.sh  | {_ON}{_FLAGS}{_ENV}",
    "run-dev-tests.sh --backend-only --e2e-only --frontend-only --all-overlays --search-quality "
    f"| {_ON}{_FLAGS}{_ENV}",
    f"run-auth-e2e.sh --fresh rel-9-9-9 --cleanup --skip-pki | {_ON}{_FLAGS}{_ENV}",
    f"opentr.sh fresh-destroy rel-9-9-9 --yes --keep-images | {_ON}{_FLAGS}{_ENV}",
]


#: The slots of the shard tests, pinned (OT_TEST_SHARD_CARDS): the stage never reads the host's GPUs
#: here, and the scratch's nvidia-smi fails, so a missed host read cannot pass.
CARDS_FOUR = "1 2 2 2"
CARDS_TWO = "1 2"
#: This host's two OT cards as the scratch's nvidia-smi reports them (STUB_GPUS): the 12 GB 3080 Ti
#: and the 48 GB A6000. A lazy slot's overrides are computed from them.
HOST_GPUS = "1, GPU-3080ti, 12288\\n2, GPU-a6000, 49140"
#: Four shards as the pipeline grants them on this host (scripts/pipeline/scheduler.py).
FOUR = {
    "OT_TEST_SHARDS": "4",
    "OT_TEST_SHARD_CARDS": CARDS_FOUR,
    "OT_TEST_SHARD_KINDS": "own own own lazy",
    "OT_GPU_BOOKED": "1,2",
    "STUB_GPUS": HOST_GPUS,
}
LAZY_ENV = {
    "OT_ENGINE_GPU_PROFILE": "rtx3080ti-12g",
    "ENGINE_RESERVED_EXTERNAL_MB": "32768",
    "OT_ENGINE__GPU__VRAM_BUDGET_MB": "44676",
}


def _norm(line: str) -> str:
    return " ".join(line.split())


@pytest.mark.parametrize("shards", [None, "1"])
def test_one_shard_runs_exactly_what_the_stage_ran_before_sharding(
    tmp_path: Path, shards: str | None
) -> None:
    proc, calls, _ = run_stage(tmp_path, {"OT_TEST_SHARDS": shards} if shards else {})
    assert proc.returncode == 0, proc.stderr
    assert [_norm(c) for c in calls] == [_norm(g) for g in GOLDEN]


def _field(line: str, name: str) -> str:
    env = line.split(" | ", 1)[1]
    after = env.split(f" {name}=", 1)[1] if f" {name}=" in f" {env}" else ""
    return after.split(" ")[0] if after else ""


def _starts(calls: list[str]) -> list[str]:
    return [c for c in calls if c.startswith("opentr.sh start dev")]


def test_four_shards_start_four_stacks_on_distinct_blocks_and_slots(tmp_path: Path) -> None:
    proc, calls, root = run_stage(tmp_path, FOUR)
    assert proc.returncode == 0, proc.stderr
    starts = _starts(calls)
    assert len(starts) == 4
    offsets = [s.split("--port-offset ")[1].split()[0] for s in starts]
    assert sorted(offsets) == ["400", "500", "600", "700"], "one port block per shard"
    projects = {f" {s} ".split(" COMPOSE_PROJECT_NAME=")[1].split()[0] for s in starts}
    assert len(projects) == 4
    # The pinned slots, one per shard, as the pipeline grants them.
    cards = sorted(s.split("ENGINE_GPU_DEVICE_ID=")[1].split()[0] for s in starts)
    assert cards == ["1", "2", "2", "2"]
    slices = sorted(
        (
            c.split(" | ")[0].split()[0],
            *(
                f"{v}={c.split(f' {v}=')[1].split(' E2E_')[0].split(' GATE_')[0].strip()}"
                for v in ("GATE_PHASES", "GATE_LIVE_SPLIT", "E2E_PHASES", "E2E_SPLIT")
            ),
        )
        for c in calls
        if c.startswith(("run-dev-tests.sh", "run-auth-e2e.sh", "run-e2e-first-run.sh"))
    )
    assert len(slices) == len(set(slices)) == 7, slices
    joined = "\n".join(calls)
    for one in (
        "GATE_LIVE_SPLIT=1/2",
        "GATE_LIVE_SPLIT=2/2",
        "E2E_SPLIT=1/2",
        "E2E_SPLIT=2/2",
        "E2E_PHASES=chat",
        "run-auth-e2e.sh",
        "run-e2e-first-run.sh",
    ):
        assert joined.count(one) == 1, one
    assert "PASS" in proc.stderr and "integration-gate" in proc.stderr
    assert (root / ".release/v9.9.9/tested-images.tsv").is_file(), "tag reads the stage's record"


def test_two_shards_carry_the_same_work(tmp_path: Path) -> None:
    proc, calls, _ = run_stage(tmp_path, {"OT_TEST_SHARDS": "2", "OT_TEST_SHARD_CARDS": CARDS_TWO})
    assert proc.returncode == 0, proc.stderr
    assert len(_starts(calls)) == 2
    joined = "\n".join(calls)
    for one in (
        "GATE_LIVE_SPLIT=1/2",
        "GATE_LIVE_SPLIT=2/2",
        "E2E_SPLIT=1/2",
        "E2E_SPLIT=2/2",
        "run-auth-e2e.sh",
        "run-e2e-first-run.sh",
    ):
        assert joined.count(one) == 1, one


def test_a_test_run_on_two_shards_fails_the_gate(tmp_path: Path) -> None:
    """A planted overlap in the shard manifests is caught by check_shard_coverage.py."""
    env = {"OT_TEST_SHARDS": "2", "OT_TEST_SHARD_CARDS": CARDS_TWO, "STUB_OVERLAP": "1"}
    proc, _, _ = run_stage(tmp_path, env)
    assert proc.returncode == 1
    assert "integration-gate" in proc.stderr and "more than one shard" in proc.stderr


def test_the_phase_one_skip_ceiling_holds_over_the_shards_together(tmp_path: Path) -> None:
    """Each shard skipped 1 (within the scratch ceiling of 1 alone); together 2 is over it."""
    env = {"OT_TEST_SHARDS": "2", "OT_TEST_SHARD_CARDS": CARDS_TWO, "STUB_SKIPPED": "1"}
    proc, _, _ = run_stage(tmp_path, env)
    assert proc.returncode == 1
    assert "NOT MEASURED" in proc.stderr and "2 skipped" in proc.stderr


@pytest.mark.parametrize("shards", ["1", "2"])
def test_every_stack_takes_the_engine_budget_of_its_own_card(tmp_path: Path, shards: str) -> None:
    """2026-12-20: a budget inherited by every stack was over GPU 1's total or under GPU 2's need.

    Unset, the engine on each card takes that card's profile budget (engine/config/profiles).
    """
    env = {
        "OT_TEST_SHARDS": shards,
        "OT_TEST_SHARD_CARDS": CARDS_TWO,
        "OT_ENGINE__GPU__VRAM_BUDGET_MB": "11264",
    }
    proc, calls, _ = run_stage(tmp_path, env)
    assert proc.returncode == 0, proc.stderr
    starts = _starts(calls)
    assert len(starts) == int(shards)
    assert [_field(s, "OT_ENGINE__GPU__VRAM_BUDGET_MB") for s in starts] == [""] * len(starts)


def test_a_step_that_prints_to_stdout_does_not_corrupt_the_shard_verdict(tmp_path: Path) -> None:
    """2026-12-20: a step's own log lines landed in the steps file and `otfresh: unbound variable` crashed the verdict."""
    env = {"OT_TEST_SHARDS": "2", "OT_TEST_SHARD_CARDS": CARDS_TWO, "STUB_NOISE": "1"}
    proc, _, root = run_stage(tmp_path, env)
    assert proc.returncode == 0, proc.stderr
    assert "unbound variable" not in proc.stderr
    steps = (root / ".release/v9.9.9/shards/s1/steps").read_text().split("\n")
    assert [ln for ln in steps if ln] == ["wizard 0", "e2e-p1-visual 0", "backend-all 0"]
    assert "project=otfresh" in (root / ".release/v9.9.9/shards/s1/shard.log").read_text()


def test_a_failing_shard_fails_the_stage_and_every_shard_still_runs(tmp_path: Path) -> None:
    env = {**FOUR, "STUB_RC": "1"}
    proc, calls, _ = run_stage(tmp_path, env)
    assert proc.returncode == 1
    assert len(_starts(calls)) == 4
    assert sum(c.startswith("run-dev-tests.sh") for c in calls) == 5


def _engine(start: str) -> dict[str, str]:
    return {name: _field(start, name) for name in (*LAZY_ENV, "ENGINE_GPU_DEVICE_ID")}


def test_the_lazy_shard_alone_runs_the_lazy_profile_on_the_a6000(tmp_path: Path) -> None:
    """Owner decision 2026-12-20: GPU 2's third stack runs rtx3080ti-12g with its neighbours reserved.

    Every other shard keeps its card's own profile (no override), so the A6000's pinned profile
    still runs in the test stage on the two own slots of GPU 2.
    """
    proc, calls, _ = run_stage(tmp_path, FOUR)
    assert proc.returncode == 0, proc.stderr
    by_project = {
        f" {s} ".split(" COMPOSE_PROJECT_NAME=")[1].split()[0]: _engine(s) for s in _starts(calls)
    }
    assert by_project["otfresh-rel-9-9-9-s4"] == {**LAZY_ENV, "ENGINE_GPU_DEVICE_ID": "2"}
    for project in ("otfresh-rel-9-9-9-s1", "otfresh-rel-9-9-9-s2", "otfresh-rel-9-9-9-s3"):
        assert {k: v for k, v in by_project[project].items() if k in LAZY_ENV} == dict.fromkeys(
            LAZY_ENV, ""
        ), project
    assert sorted(e["ENGINE_GPU_DEVICE_ID"] for e in by_project.values()) == ["1", "2", "2", "2"]


@pytest.mark.parametrize(
    "env",
    [
        # Cards named by hand: a card's third shard takes its lazy slot.
        {"OT_TEST_SHARDS": "4", "OT_TEST_SHARD_CARDS": CARDS_FOUR},
        # No cards named: the booked cards' layouts, own slots then lazy ones.
        {"OT_TEST_SHARDS": "4"},
    ],
)
def test_the_lazy_slot_is_derived_from_the_cards_layout_outside_the_pipeline(
    tmp_path: Path, env: dict[str, str]
) -> None:
    proc, calls, _ = run_stage(tmp_path, {**env, "OT_GPU_BOOKED": "1,2", "STUB_GPUS": HOST_GPUS})
    assert proc.returncode == 0, proc.stderr
    lazy = [s for s in _starts(calls) if _field(s, "OT_ENGINE_GPU_PROFILE")]
    assert len(lazy) == 1 and _engine(lazy[0]) == {**LAZY_ENV, "ENGINE_GPU_DEVICE_ID": "2"}


def test_a_lazy_shard_whose_slot_cannot_be_read_does_not_start(tmp_path: Path) -> None:
    """No pinned stack is ever started in a lazy slot: an unreadable card is a precondition."""
    env = {k: v for k, v in FOUR.items() if k != "STUB_GPUS"}
    proc, calls, _ = run_stage(tmp_path, env)
    assert proc.returncode == 3, proc.stderr
    assert "shard 4: could not start" in proc.stderr
    assert not [s for s in _starts(calls) if "otfresh-rel-9-9-9-s4" in s]


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ({"OT_TEST_SHARDS": "4", "OT_TEST_SHARD_CARDS": "1"}, "only 1 GPU slot(s) for 4 shards"),
        ({"OT_TEST_SHARDS": "3", "OT_TEST_SHARD_CARDS": CARDS_TWO}, "must be 1, 2 or 4"),
        (
            {**FOUR, "OT_TEST_SHARD_KINDS": "own lazy"},
            "OT_TEST_SHARD_KINDS names 2 slot(s) for 4 card(s)",
        ),
    ],
)
def test_shards_without_slots_or_with_an_odd_count_are_a_precondition(
    tmp_path: Path, env: dict[str, str], why: str
) -> None:
    proc, calls, _ = run_stage(tmp_path, env)
    assert proc.returncode == 3 and why in proc.stderr
    assert not _starts(calls)


def _span_kinds(line: str) -> set[str]:
    """What a stub call does to the host: drives a browser, churns its network, or both."""
    name, args = line.split(" ", 1)[0], line.split(" | ", 1)[0]
    kinds: set[str] = set()
    if name in ("run-e2e-first-run.sh", "run-auth-e2e.sh") or (
        name == "run-dev-tests.sh" and "--e2e-only" in args
    ):
        kinds.add("browser")
    if name == "run-auth-e2e.sh" or (name == "run-dev-tests.sh" and "--backend-only" in args):
        kinds.add("churn")
    if name == "opentr.sh" and (" start " in f" {args} " or "fresh-destroy" in args):
        kinds.add("churn")
    return kinds


@pytest.mark.parametrize(
    "shards", [FOUR, {"OT_TEST_SHARDS": "2", "OT_TEST_SHARD_CARDS": CARDS_TWO}]
)
def test_no_browser_step_overlaps_a_step_that_churns_the_host_network(
    tmp_path: Path, shards: dict[str, str]
) -> None:
    """2026-12-21: shard 2's e2e ran while shard 1's backend gate started containers and networks.

    Chromium aborted requests with net::ERR_NETWORK_CHANGED and three browser tests failed. Every
    stub call here lasts 0.4 s, so any two the stage lets run at once overlap in the span log.
    """
    spans_log = tmp_path / "spans.log"
    proc, calls, _ = run_stage(tmp_path, {**shards, "SPANS_LOG": str(spans_log)})
    assert proc.returncode == 0, proc.stderr
    spans = []
    for line in spans_log.read_text().splitlines():
        start, end, call = line.split(" ", 2)
        spans.append((float(start), float(end), call, _span_kinds(call)))
    browsers = [s for s in spans if "browser" in s[3]]
    churns = [s for s in spans if "churn" in s[3]]
    assert browsers and churns, spans
    assert len(spans) == len([c for c in calls if _span_kinds(c)]), "every step logged its span"
    clashes = [
        (b[2], c[2]) for b in browsers for c in churns if b is not c and b[0] < c[1] and c[0] < b[1]
    ]
    assert not clashes, clashes


def test_a_shard_that_dies_before_a_barrier_does_not_hold_the_others(tmp_path: Path) -> None:
    """Shard 4 cannot start; shards 1-3 pass every barrier on its exit marker and run every step."""
    env = {k: v for k, v in FOUR.items() if k != "STUB_GPUS"}
    proc, calls, root = run_stage(tmp_path, {**env, "OT_TEST_SHARD_BARRIER_TIMEOUT": "60"})
    assert proc.returncode == 3, proc.stderr
    assert "timed out" not in proc.stderr
    for i, steps in ((1, ["wizard 0", "backend-all 0"]), (3, ["e2e-p1-visual 0"])):
        text = (root / f".release/v9.9.9/shards/s{i}/steps").read_text()
        assert text.split() == " ".join(steps).split(), (i, text)


def test_a_barrier_that_times_out_is_a_recorded_failure(tmp_path: Path) -> None:
    """A shard stuck past the barrier bound fails the stage; it is never a silent pass or skip."""
    env = {
        "OT_TEST_SHARDS": "2",
        "OT_TEST_SHARD_CARDS": CARDS_TWO,
        "OT_TEST_SHARD_BARRIER_TIMEOUT": "1",
        "SPANS_LOG": str(tmp_path / "spans.log"),
        "STUB_SPAN_S": "3",
    }
    proc, _, root = run_stage(tmp_path, env)
    assert proc.returncode == 1, proc.stderr
    assert "integration-gate" in proc.stderr and "barrier-browser" in proc.stderr
    assert "barrier-browser 1" in (root / ".release/v9.9.9/shards/s2/steps").read_text()
