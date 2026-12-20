"""Leg llm-real of scripts/pipeline/legs.toml: the real-model LLM smoke needs two booked cards."""

from __future__ import annotations

from typing import Any

from tests.unit.tooling._pipeline_pkg import PIPELINE
from tests.unit.tooling._pipeline_pkg import load

model = load("model")
scheduler = load("scheduler")


def _leg() -> tuple[Any, Any]:
    table = model.load(PIPELINE / "legs.toml")
    return table, table.legs["llm-real"]


def test_llm_real_is_in_prep_and_round_on_its_own_port_block() -> None:
    _, leg = _leg()
    assert set(leg.modes) == {"prep", "round"}
    assert "ports:llm" in leg.resources
    assert "release-gate" not in leg.resources and "stock" not in leg.resources
    assert "smoke-on-built.sh llm {version}" in leg.command


def test_llm_real_is_not_run_with_one_card_booked() -> None:
    table, leg = _leg()
    pool = scheduler.ResourcePool(table.tracks, {"1": 1})
    reason = pool.never_fits(leg)
    assert reason is not None and "2 distinct GPU card(s); 1 card(s) booked" in reason


def test_llm_real_is_scheduled_on_the_second_card_with_two_booked() -> None:
    table, leg = _leg()
    pool = scheduler.ResourcePool(table.tracks, {"1": 1, "2": 1})
    assert pool.never_fits(leg) is None
    grant = pool.try_acquire(leg)
    assert grant is not None
    assert sorted(grant.cards) == ["1", "2"]
