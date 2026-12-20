"""Legs llm-real and 3-pki of scripts/pipeline/legs.toml: the GPU each one really occupies.

llm-real runs the pipeline smoke against the Anthropic API (owner decision 2026-12-20), so it holds
ONE engine slot and no vLLM card; the local vLLM is the opt-in ``llm-local`` mode of
scripts/test/smoke-on-built.sh and no leg. 3-pki starts a GPU prod stack, so it holds one slot.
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


def test_llm_real_holds_one_engine_slot_and_no_second_card() -> None:
    leg = _table().legs["llm-real"]
    assert leg.resources == ("gpu", "ports:llm")
    assert leg.gpu_slots == 1 and not leg.sharded and not leg.whole_card


def test_llm_real_runs_with_one_booked_card() -> None:
    table = _table()
    pool = scheduler.ResourcePool(table.tracks, {"1": 1})
    assert pool.never_fits(table.legs["llm-real"]) is None
    grant = pool.try_acquire(table.legs["llm-real"])
    assert grant is not None and grant.cards == ("1",)


def test_llm_real_shares_a_card_with_another_single_slot_leg() -> None:
    table = _table()
    pool = scheduler.ResourcePool(table.tracks, {"1": 2})
    first = pool.try_acquire(table.legs["llm-real"])
    assert first is not None and first.cards == ("1",)
    smoke = model.Leg("2c", "", "true", ("prep",), 10, 1, resources=("gpu",))
    second = pool.try_acquire(smoke)
    assert second is not None and second.cards == ("1",), "no vLLM holds the card any more"


def test_llm_real_names_the_provider_and_its_no_key_verdict() -> None:
    leg = _table().legs["llm-real"]
    assert "Anthropic" in leg.description and "NOT MEASURED" in leg.description
    assert "gpu:card+1" not in leg.resources


def test_the_pki_leg_holds_a_gpu_slot_for_its_gpu_prod_stack() -> None:
    leg = _table().legs["3-pki"]
    assert leg.gpu_slots == 1 and not leg.sharded
