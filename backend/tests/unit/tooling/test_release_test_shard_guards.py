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


# ── GPU capacity: stacks per card against its slots (scripts/lib/gpu_slots.py) ──────────────────

_A6000 = "2, GPU-a6000, 49140"
_3080TI = "1, GPU-3080ti, 12288"


def _capacity(tmp_path: Path, gpus: str, holders: list[str], env: dict[str, str] | None = None):
    """Our stack ``otfresh-rel-x-s1`` plus ``holders`` (``project|image|cards|env json``) on the host."""
    rows = tmp_path / "inspect.rows"
    rows.write_text("".join(f"{h}\n" for h in holders))
    docker = f'[ "$1" = ps ] && {{ echo c1; exit 0; }}; cat {rows}'
    smi = f'case "$*" in *query-gpu*) printf "{gpus}\\n" ;; esac'
    return _run(
        tmp_path,
        "fresh_stack_check_gpu_capacity rel-x-s1",
        {"docker": docker, "nvidia-smi": smi},
        {"OT_GPU_BOOKED": "1,2", **(env or {})},
    )


def _stack(project: str, card: str, profile: str = "auto") -> str:
    env = f'["PATH=/usr/bin","OT_ENGINE__GPU__PROFILE={profile}"]'
    return f"{project}|opentranscribe-engine:{project}|{card}|{env}"


def test_the_capacity_check_refuses_a_second_stack_on_a_one_slot_card(tmp_path: Path) -> None:
    """The 12 GB card has one slot: the 2026-12-02 two-engine OOM stays impossible."""
    alone = _capacity(tmp_path, _3080TI, [_stack("otfresh-rel-x-s1", "1")])
    assert alone[0] == 0, alone[1]
    rc, err = _capacity(
        tmp_path, _3080TI, [_stack("otfresh-rel-x-s1", "1"), _stack("transcribe-app", "1")]
    )
    assert rc == 1 and "GPU 1 holds 2" in err and "1 slot" in err, err


def test_a_48_gb_card_takes_two_stacks_and_refuses_a_third(tmp_path: Path) -> None:
    """An engine on the A6000 commits 15966 MB (its profile pins every model): two fit, not three."""
    two = [_stack(f"otfresh-rel-x-s{i}", "2") for i in (1, 2)]
    assert _capacity(tmp_path, _A6000, two)[0] == 0
    rc, err = _capacity(tmp_path, _A6000, [*two, _stack("otfresh-rel-x-s3", "2")])
    assert rc == 1 and "GPU 2 holds 3" in err


def test_a_third_stack_on_the_a6000_fits_only_on_the_lazy_profile(tmp_path: Path) -> None:
    """Owner decision 2026-12-20: two pinned stacks plus one on rtx3080ti-12g; never two lazy extra."""
    two = [_stack(f"otfresh-rel-x-s{i}", "2") for i in (1, 2)]
    lazy = _stack("otfresh-rel-x-s3", "2", "rtx3080ti-12g")
    assert _capacity(tmp_path, _A6000, [*two, lazy])[0] == 0
    rc, err = _capacity(
        tmp_path, _A6000, [*two, lazy, _stack("otfresh-rel-x-s4", "2", "rtx3080ti-12g")]
    )
    assert rc == 1 and "GPU 2 holds 4" in err and "2 lazy" in err, err


def test_a_lazy_slot_whose_engine_kept_the_pinned_profile_is_refused(tmp_path: Path) -> None:
    """The overrides must reach the engine container (a .env value could win over the export)."""
    others = [_stack(f"otfresh-rel-x-s{i}", "2") for i in (2, 3)]
    slot = {"FRESH_STACK_ENGINE_SLOT": "lazy"}
    rc, err = _capacity(tmp_path, _A6000, [_stack("otfresh-rel-x-s1", "2"), *others], slot)
    assert rc == 1 and "lazy profile" in err, err
    ours = _stack("otfresh-rel-x-s1", "2", "rtx3080ti-12g")
    assert _capacity(tmp_path, _A6000, [ours, *others], slot)[0] == 0


def test_an_unbooked_card_and_gpu_0_without_a_relay_booking_refuse(tmp_path: Path) -> None:
    rc, err = _capacity(tmp_path, _A6000, [_stack("otfresh-rel-x-s1", "2")], {"OT_GPU_BOOKED": "1"})
    assert rc == 1 and "not usable" in err
    gpu0 = "0, GPU-zero, 49140"
    rc, err = _capacity(tmp_path, gpu0, [_stack("otfresh-rel-x-s1", "0")], {"OT_GPU_BOOKED": "0"})
    assert rc == 1 and "GPU 0" in err
    booked = {"OT_GPU_BOOKED": "0", "OT_GPU0_RELAY_REF": "relay-123"}
    assert _capacity(tmp_path, gpu0, [_stack("otfresh-rel-x-s1", "0")], booked)[0] == 0


def test_unreadable_gpus_refuse_rather_than_read_as_free(tmp_path: Path) -> None:
    rows = tmp_path / "inspect.rows"
    rows.write_text(_stack("otfresh-rel-x-s1", "1") + "\n")
    docker = f'[ "$1" = ps ] && {{ echo c1; exit 0; }}; cat {rows}'
    rc, err = _run(
        tmp_path,
        "fresh_stack_check_gpu_capacity rel-x-s1",
        {"docker": docker, "nvidia-smi": "exit 9"},
        {},
    )
    assert rc == 1 and "could not be read" in err
