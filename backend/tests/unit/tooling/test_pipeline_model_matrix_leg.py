"""Leg 2e of scripts/pipeline/legs.toml: the model matrix on one card, its own fresh stack and port block."""

from __future__ import annotations

from typing import Any

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load

model = load("model")
scheduler = load("scheduler")


def _table() -> Any:
    return model.load(PIPELINE / "legs.toml")


def test_2e_is_a_smoke_leg_in_prep_and_round_on_its_own_port_block() -> None:
    leg = _table().legs["2e"]
    assert set(leg.modes) == {"prep", "round"}
    assert leg.contract == "smoke"
    assert "ports:smoke-e" in leg.resources and "gpu" in leg.resources
    assert "release-gate" not in leg.resources and "stock" not in leg.resources
    assert leg.command == "scripts/test/smoke-on-built.sh 2e {version}"
    assert leg.deps == ("build", "pre")
    assert leg.matrix in (None, ""), "2e is pipeline-only: test-matrix.sh has no row for it"


def test_2e_holds_one_gpu_slot_not_a_whole_card() -> None:
    table = _table()
    leg = table.legs["2e"]
    assert leg.gpu_slots == 1 and not leg.sharded
    pool = scheduler.ResourcePool(table.tracks, {"1": 1})
    assert pool.never_fits(leg) is None
    assert pool.try_acquire(leg) is not None


def test_the_port_block_of_2e_is_registered_and_collides_with_no_other() -> None:
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "port_blocks", ROOT / "scripts/lib/port_blocks.py"
    )
    assert spec is not None and spec.loader is not None
    port_blocks = importlib.util.module_from_spec(spec)
    sys.modules["port_blocks"] = port_blocks
    spec.loader.exec_module(port_blocks)
    assert port_blocks.BLOCKS["smoke-e"] == 11500
    assert port_blocks.overlaps(ROOT) == []


def test_speed_is_a_pipeline_only_smoke_leg_on_its_own_port_block() -> None:
    table = _table()
    leg = table.legs["speed"]
    assert set(leg.modes) == {"prep", "round"} and leg.contract == "smoke"
    assert "ports:speed" in leg.resources and "gpu" in leg.resources
    assert leg.command == "scripts/test/smoke-on-built.sh speed {version}"
    assert leg.deps == ("build", "pre") and leg.gpu_slots == 1 and not leg.sharded
    assert leg.matrix in (None, "")
