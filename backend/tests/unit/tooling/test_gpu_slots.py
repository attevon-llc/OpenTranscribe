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
import tomllib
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


def test_a_3080ti_holds_one_stack_and_an_a6000_two_pinned_and_one_lazy() -> None:
    assert gpu_slots.slots(_gpus()[1], foreign_used_mib=0) == 1
    assert gpu_slots.layout(_gpus()[1], foreign_used_mib=0) == ("own",)
    # floor((49140 - 1024) / 16384) = 2 pinned stacks (three would need 49152 MiB); the
    # 48116 - 32768 = 15348 MiB left holds one 12720 MiB lazy stack.
    assert gpu_slots.layout(_gpus()[2], foreign_used_mib=0) == ("own", "own", "lazy")
    assert gpu_slots.slots(_gpus()[2], foreign_used_mib=0) == 3


def _profile(name: str) -> dict[str, Any]:
    with (REPO_ROOT / "engine" / "config" / "profiles" / f"{name}.toml").open("rb") as fh:
        data: dict[str, Any] = tomllib.load(fh)
    return data


def test_the_lazy_profile_pins_no_model_and_runs_the_a6000_kernels() -> None:
    """The lazy stack runs a shipped profile the engine already serves on the A6000's tier."""
    lazy, pinned = _profile(gpu_slots.LAZY_PROFILE), _profile("a6000-48g")
    assert lazy["gpu"]["kernel_tier"] == pinned["gpu"]["kernel_tier"] == "sm86"
    assert (
        'residency = "pinned"'
        not in (
            REPO_ROOT / "engine" / "config" / "profiles" / f"{gpu_slots.LAZY_PROFILE}.toml"
        ).read_text()
    )
    assert gpu_slots.lazy_profile_budget_mib() == lazy["gpu"]["vram_budget_mb"] == 11908
    # Its whole budget, headroom included, sits inside the lazy slot.
    assert lazy["gpu"]["vram_budget_mb"] <= gpu_slots.LAZY_CLASS_SLOT_MIB


def test_two_pinned_and_one_lazy_stack_fit_the_a6000_and_no_governor_over_commits() -> None:
    """The arithmetic of the owner's 2026-12-20 decision (third stack on GPU 2), from the files.

    Governor (engine/crates/ot-engine-gpu/src/governor.rs): usable = budget - headroom -
    reserved_external - pcm_arena; effective = usable - max(0, external - reserved_external),
    external = what the card's other processes hold (NVML).
    """
    a6000 = _gpus()[2]
    env = gpu_slots.slot_env(a6000, 0, "lazy", {})
    assert env == {
        "OT_ENGINE_GPU_PROFILE": "rtx3080ti-12g",
        "ENGINE_RESERVED_EXTERNAL_MB": "32768",
        "OT_ENGINE__GPU__VRAM_BUDGET_MB": "44676",
    }
    lazy = _profile("rtx3080ti-12g")["gpu"]
    reserved = int(env["ENGINE_RESERVED_EXTERNAL_MB"])
    budget = int(env["OT_ENGINE__GPU__VRAM_BUDGET_MB"])
    usable = budget - lazy["headroom_mb"] - reserved - lazy["pcm_arena_mb"]
    # The lazy engine's own leases stay what they are on the 12 GB card: 11908 - 928 - 512.
    assert usable == 10468
    # Two pinned neighbours at their slots: nothing is taken off the lazy engine's budget.
    neighbours = 2 * gpu_slots.PINNED_CLASS_SLOT_MIB
    assert usable - max(0, neighbours - reserved) == usable
    # Without the reservation the profile alone would leave the lazy engine nothing to lease.
    assert max(0, lazy["vram_budget_mb"] - 1440 - neighbours) == 0
    # Everything at its ceiling still fits the card, the reserve kept free.
    assert neighbours + budget - reserved + gpu_slots.DEFAULT_RESERVE_MIB <= a6000.total_mib
    assert budget <= a6000.total_mib, "the engine refuses a budget over the card's total"
    assert 2 * gpu_slots.PINNED_CLASS_SLOT_MIB + gpu_slots.LAZY_CLASS_SLOT_MIB + 1024 == 46512


def test_a_pinned_slot_and_a_small_card_get_no_engine_overrides() -> None:
    assert gpu_slots.slot_env(_gpus()[2], 0, "own", {}) == {}
    with pytest.raises(gpu_slots.CardRefusedError, match="no lazy slot"):
        gpu_slots.slot_env(_gpus()[1], 0, "lazy", {})


def test_foreign_memory_is_part_of_the_lazy_stacks_reservation() -> None:
    """Foreign use counts toward the reservation, so it is not taken off the lazy budget twice."""
    a6000 = _gpus()[2]
    assert gpu_slots.layout(a6000, foreign_used_mib=1500) == ("own", "own", "lazy")
    env = gpu_slots.slot_env(a6000, 1500, "lazy", {})
    assert env["ENGINE_RESERVED_EXTERNAL_MB"] == str(32768 + 1500)
    assert env["OT_ENGINE__GPU__VRAM_BUDGET_MB"] == str(11908 + 32768 + 1500)
    # 2600 MiB of foreign use leaves 12748 after the two pinned slots: still one lazy stack;
    # 2700 leaves 12648, under the 12720 slot.
    assert gpu_slots.layout(a6000, foreign_used_mib=2600) == ("own", "own", "lazy")
    assert gpu_slots.layout(a6000, foreign_used_mib=2700) == ("own", "own")


def test_the_slot_size_follows_the_card_class() -> None:
    """A card of 20 GiB or more pins the Whisper slot; a smaller one loads every model lazily."""
    a6000, ti = _gpus()[2], _gpus()[1]
    # The engine's own validator, 2026-12-20 on the A6000: committed 15966 MB, which is now the
    # pinned set (12186) with the lazy Parakeet v3 (3780) loaded.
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
    # One size for every stack: no lazy slot is added beside it.
    assert set(gpu_slots.layout(_gpus()[2], foreign_used_mib=0)) == {"own"}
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
    # A third stack on the A6000 fits only when it runs the lazy profile.
    assert gpu_slots.capacity_ok(two, foreign_used_mib=0, holders=3) is False
    assert gpu_slots.capacity_ok(two, foreign_used_mib=0, holders=3, lazy_holders=1) is True
    assert gpu_slots.capacity_ok(two, foreign_used_mib=0, holders=4, lazy_holders=2) is False
    # A lazy stack is smaller, so it may also sit in a pinned slot.
    assert gpu_slots.capacity_ok(two, foreign_used_mib=0, holders=2, lazy_holders=2) is True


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
    assert out.stdout.strip() == "3"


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
    env = {"OT_GPU_BOOKED": "2"}
    assert _run("check", "2", "--holders", "3", *args, env=env).returncode == 1
    lazy = _run("check", "2", "--holders", "3", "--lazy", "1", *args, env=env)
    assert lazy.returncode == 0, lazy.stderr


def test_cli_prints_the_layout_the_lazy_profile_and_the_lazy_slots_env(tmp_path: Path) -> None:
    gpus = tmp_path / "gpus.csv"
    gpus.write_text(GPU_CSV)
    args = ("--gpus-csv", str(gpus), "--apps-csv", "/dev/null")
    env = {"OT_GPU_BOOKED": "1,2"}
    assert _run("layout", "2", *args, env=env).stdout.split() == ["own", "own", "lazy"]
    assert _run("layout", "1", *args, env=env).stdout.split() == ["own"]
    assert _run("lazy-profile", env=env).stdout.strip() == "rtx3080ti-12g"
    out = _run("slot-env", "2", "--kind", "lazy", *args, env=env)
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == [
        "OT_ENGINE_GPU_PROFILE=rtx3080ti-12g",
        "ENGINE_RESERVED_EXTERNAL_MB=32768",
        "OT_ENGINE__GPU__VRAM_BUDGET_MB=44676",
    ]
    assert _run("slot-env", "2", "--kind", "own", *args, env=env).stdout == ""
    small = _run("slot-env", "1", "--kind", "lazy", *args, env=env)
    assert small.returncode == 3 and "no lazy slot" in small.stderr
