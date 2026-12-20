"""scripts/lib/gpu_slots.py: how many engine stacks a booked GPU holds.

The 2026-12-02 failure (two engines on the 12 GB 3080 Ti ran out of VRAM) must stay impossible
while a 48 GB A6000 may hold several, each slot as large as what an engine on THAT card commits
(2026-12-20: the A6000's profile commits 15966 MB, so a 12720 MiB slot put three stacks on a card
with room for two). GPU 0 is another project's card and is refused unless a relay
booking reference is set; GPU 2 is refused unless it is booked.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT = REPO_ROOT / "scripts" / "lib" / "gpu_slots.py"
_spec = importlib.util.spec_from_file_location("gpu_slots", _SCRIPT)
assert _spec is not None and _spec.loader is not None
gpu_slots = importlib.util.module_from_spec(_spec)
sys.modules["gpu_slots"] = gpu_slots
_spec.loader.exec_module(gpu_slots)

GPU_CSV = """\
0, GPU-aaaa, 49140
1, GPU-bbbb, 12288
2, GPU-cccc, 49140
"""


def _gpus() -> list[Any]:
    gpus: list[Any] = gpu_slots.parse_gpus(GPU_CSV)
    return gpus


def test_a_3080ti_holds_one_stack_and_an_a6000_two() -> None:
    assert gpu_slots.slots(_gpus()[1], foreign_used_mib=0) == 1
    # floor((49140 - 1024) / 16384): three stacks would need 49152 MiB.
    assert gpu_slots.slots(_gpus()[2], foreign_used_mib=0) == 2


def test_the_slot_size_follows_the_card_class() -> None:
    """A card of 20 GiB or more runs a profile that pins every model; a smaller one loads lazily."""
    a6000, ti = _gpus()[2], _gpus()[1]
    # The engine's own validator, 2026-12-20 on the A6000: committed 15966 MB.
    assert gpu_slots.slot_mib(a6000, {}) == 16384 > 15966
    assert gpu_slots.slot_mib(ti, {}) == 12720
    l4 = gpu_slots.Gpu(3, "GPU-l4", 23034)
    assert gpu_slots.slot_mib(l4, {}) == 16384
    assert gpu_slots.slots(l4, foreign_used_mib=0, env={}) == 1


def test_foreign_memory_shrinks_the_slots_and_can_remove_the_last() -> None:
    a6000 = _gpus()[2]
    assert gpu_slots.slots(a6000, foreign_used_mib=20000) == 1
    # Another project fills the card: even the single-stack floor does not apply.
    assert gpu_slots.slots(_gpus()[1], foreign_used_mib=9000) == 0


def test_the_slot_size_is_a_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OT_ENGINE_SLOT_MIB", "6144")
    assert gpu_slots.slots(_gpus()[2], foreign_used_mib=0) == 7
    assert gpu_slots.slot_mib(_gpus()[1], {"OT_ENGINE_SLOT_MIB": "6144"}) == 6144


def test_gpu0_is_refused_even_when_booked_without_a_relay_reference() -> None:
    env = {"OT_GPU_BOOKED": "0,1"}
    with pytest.raises(gpu_slots.CardRefusedError, match="OT_GPU0_RELAY_REF"):
        gpu_slots.require_allowed(_gpus()[0], env)
    gpu_slots.require_allowed(_gpus()[1], env)


def test_gpu0_is_allowed_with_a_relay_reference_when_booked() -> None:
    gpu0 = _gpus()[0]
    assert (
        gpu_slots.require_allowed(gpu0, {"OT_GPU_BOOKED": "0", "OT_GPU0_RELAY_REF": "msg-1"})
        is gpu0
    )


def test_gpu0_with_a_reference_but_not_booked_is_still_refused() -> None:
    with pytest.raises(gpu_slots.CardRefusedError):
        gpu_slots.require_allowed(_gpus()[0], {"OT_GPU_BOOKED": "1", "OT_GPU0_RELAY_REF": "msg-1"})


def test_gpu2_is_refused_unless_booked_and_allowed_when_listed() -> None:
    with pytest.raises(gpu_slots.CardRefusedError, match="not booked"):
        gpu_slots.require_allowed(_gpus()[2], {})
    gpu_slots.require_allowed(_gpus()[2], {"OT_GPU_BOOKED": "1,2"})


def test_a_card_may_be_booked_by_uuid() -> None:
    gpu2 = _gpus()[2]
    assert gpu_slots.require_allowed(gpu2, {"OT_GPU_BOOKED": "GPU-cccc"}) is gpu2


def test_capacity_refuses_a_second_stack_on_a_one_slot_card() -> None:
    two = _gpus()[2]
    one = _gpus()[1]
    assert gpu_slots.capacity_ok(one, foreign_used_mib=0, holders=1) is True
    assert gpu_slots.capacity_ok(one, foreign_used_mib=0, holders=2) is False
    assert gpu_slots.capacity_ok(two, foreign_used_mib=0, holders=2) is True
    assert gpu_slots.capacity_ok(two, foreign_used_mib=0, holders=3) is False


def test_foreign_memory_counts_only_processes_outside_ot_containers() -> None:
    apps = "GPU-bbbb, 100, 7000\nGPU-bbbb, 200, 3000\nGPU-cccc, 300, 500\n"
    foreign = gpu_slots.foreign_used_by_uuid(apps, ot_pids={100})
    assert foreign == {"GPU-bbbb": 3000, "GPU-cccc": 500}


def _run(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        env={"PATH": "/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_prints_slots_from_csv_files(tmp_path: Path) -> None:
    gpus = tmp_path / "gpus.csv"
    gpus.write_text(GPU_CSV)
    out = _run(
        "slots",
        "2",
        "--gpus-csv",
        str(gpus),
        "--apps-csv",
        "/dev/null",
        env={"OT_GPU_BOOKED": "1,2"},
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "2"


def test_cli_refuses_an_unbooked_card_with_exit_3(tmp_path: Path) -> None:
    gpus = tmp_path / "gpus.csv"
    gpus.write_text(GPU_CSV)
    out = _run("slots", "2", "--gpus-csv", str(gpus), "--apps-csv", "/dev/null", env={})
    assert out.returncode == 3
    assert "not booked" in out.stderr


def test_cli_check_exits_1_when_holders_exceed_slots(tmp_path: Path) -> None:
    gpus = tmp_path / "gpus.csv"
    gpus.write_text(GPU_CSV)
    args = ("--gpus-csv", str(gpus), "--apps-csv", "/dev/null")
    env = {"OT_GPU_BOOKED": "1"}
    assert _run("check", "1", "--holders", "1", *args, env=env).returncode == 0
    assert _run("check", "1", "--holders", "2", *args, env=env).returncode == 1
