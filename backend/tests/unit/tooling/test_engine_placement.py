"""The engine's card is named by bus id, which does not change when a container renumbers cards."""

from __future__ import annotations

import pytest

from tests.fixtures.engine_placement import declared_bus_ids
from tests.fixtures.engine_placement import engine_card_bus_ids

pytestmark = pytest.mark.unit

# A gate container given only the host's card 1: nvidia-smi inside it calls that card index 0.
GPUS_IN_CONTAINER = "00000000:04:00.0, GPU-aaaa\n"
APPS = "4242, GPU-aaaa\n999, GPU-aaaa\n"


def test_a_renumbered_card_is_still_the_card_the_engine_is_declared_on():
    cards = engine_card_bus_ids(GPUS_IN_CONTAINER, APPS, {"4242"})
    declared, forbidden = declared_bus_ids("00000000:04:00.0", '["00000000:03:00.0"]')

    assert cards == {declared}
    assert not cards & forbidden


def test_the_forbidden_card_is_recognised_by_its_bus_id():
    gpus = "00000000:03:00.0, GPU-bbbb\n"
    cards = engine_card_bus_ids(gpus, "4242, GPU-bbbb\n", {"4242"})
    _, forbidden = declared_bus_ids("00000000:04:00.0", '["00000000:03:00.0"]')

    assert cards & forbidden


def test_a_process_that_is_not_the_engine_is_not_counted():
    assert engine_card_bus_ids(GPUS_IN_CONTAINER, "999, GPU-aaaa\n", {"4242"}) == set()


def test_a_bus_id_printed_with_a_short_domain_or_upper_case_matches():
    assert engine_card_bus_ids("0000:04:00.0, GPU-aaaa\n", "1, GPU-aaaa\n", {"1"}) == {
        "00000000:04:00.0"
    }
    declared, _ = declared_bus_ids("00000000:0A:00.0", "")
    assert declared == "00000000:0a:00.0"
