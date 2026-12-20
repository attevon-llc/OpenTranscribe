"""The A6000's pinned engine profile stays covered once GPU 2's third stack runs the lazy one.

Owner decision 2026-12-20: the release ``test`` leg runs four shards, the fourth on a lazy slot of
GPU 2 (``scripts/lib/gpu_slots.py``). The tier row ``engine-profile-pinned`` of
``scripts/guards/tiers.toml`` names the legs that still run ``a6000-48g``; each must exist in the
round and, placed on this host's cards, hold an own slot of the 48 GB card.
"""

from __future__ import annotations

import tomllib
from typing import Any

import pytest

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import ROOT
from tests.unit.tooling._pipeline_pkg import load

pytestmark = pytest.mark.unit

cli = load("cli")
model = load("model")
scenarios = load("scenarios")

#: This host's OT cards (GPU 0 is never booked): the 12 GB 3080 Ti and the 48 GB A6000.
GPUS = "1, GPU-3080ti, 12288\n2, GPU-a6000, 49140\n"
PINNED_CARD = "2"


def _row() -> dict[str, Any]:
    with (ROOT / "scripts" / "guards" / "tiers.toml").open("rb") as fh:
        row: dict[str, Any] = tomllib.load(fh)["tier"]["engine-profile-pinned"]
    return row


def _round() -> Any:
    table = model.load(PIPELINE / "legs.toml")
    return scenarios.expand(table, scenarios.scenario_ids(ROOT))


def test_the_row_names_at_least_two_legs_besides_the_sharded_test() -> None:
    legs = _row()["legs"]
    assert "test" in legs
    assert len([leg for leg in legs if leg != "test"]) >= 2


@pytest.mark.parametrize("leg_id", _row()["legs"])
def test_each_named_leg_runs_the_pinned_profile_on_the_48_gb_card(leg_id: str) -> None:
    table = _round()
    assert leg_id in table.legs, f"{leg_id} is not a leg of the round"
    leg = table.legs[leg_id]
    pool = cli.gpu_pool(table.tracks, {"OT_GPU_BOOKED": "1,2"}, lambda: (GPUS, ""))
    grant = pool.try_acquire(leg)
    assert grant is not None, f"{leg_id} could not be placed on an idle pool"
    on_pinned = [k for c, k in zip(grant.cards, grant.kinds, strict=True) if c == PINNED_CARD]
    assert "own" in on_pinned, (leg_id, grant.cards, grant.kinds)


def test_the_four_shard_grant_keeps_two_pinned_stacks_on_the_a6000() -> None:
    table = _round()
    pool = cli.gpu_pool(table.tracks, {"OT_GPU_BOOKED": "1,2"}, lambda: (GPUS, ""))
    grant = pool.try_acquire(table.legs["test"])
    assert grant is not None and grant.shards == 4
    kinds = [k for c, k in zip(grant.cards, grant.kinds, strict=True) if c == PINNED_CARD]
    assert kinds.count("own") == 2 and kinds.count("lazy") == 1
