"""Legs llm-real and 3-pki of scripts/pipeline/legs.toml: the GPU each one really occupies.

llm-real starts a vLLM with ``--gpu-memory-utilization 0.85`` on its card
(deploy/compose/dev/docker-compose.llm-test.yml), so it holds every slot of that card plus the
engine's slot on another; 3-pki starts a GPU prod stack, so it holds one slot.
"""

from __future__ import annotations

from typing import Any

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load

model = load("model")
runner = load("runner")
scheduler = load("scheduler")


def _table() -> Any:
    return model.load(PIPELINE / "legs.toml")


def test_llm_real_is_in_prep_and_round_on_its_own_port_block() -> None:
    leg = _table().legs["llm-real"]
    assert set(leg.modes) == {"prep", "round"}
    assert "ports:llm" in leg.resources
    assert "release-gate" not in leg.resources and "stock" not in leg.resources
    assert "smoke-on-built.sh llm {version}" in leg.command


def test_llm_real_is_not_run_with_one_card_booked() -> None:
    table = _table()
    pool = scheduler.ResourcePool(table.tracks, {"1": 3})
    reason = pool.never_fits(table.legs["llm-real"])
    assert reason is not None and "whole GPU card plus one slot on another card" in reason


def test_llm_real_is_scheduled_on_the_second_card_with_two_booked() -> None:
    table = _table()
    pool = scheduler.ResourcePool(table.tracks, {"1": 1, "2": 3})
    grant = pool.try_acquire(table.legs["llm-real"])
    assert grant is not None
    assert grant.cards == ("1", "2", "2", "2")
    assert sum(pool.gpu_total.values()) == 4
    smoke = model.Leg("2c", "", "true", ("prep",), 10, 1, resources=("gpu",))
    assert pool.try_acquire(smoke) is None, "nothing else may share the vLLM card"


def test_the_pki_leg_holds_a_gpu_slot_for_its_gpu_prod_stack() -> None:
    leg = _table().legs["3-pki"]
    assert leg.gpu_slots == 1 and not leg.sharded
