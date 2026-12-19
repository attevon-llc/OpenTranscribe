"""``fixtures.collection_gc``: collected items are frozen out of the collector, which is back on.

The plugin turns the cyclic collector off while pytest collects and then runs ``gc.collect()``,
``gc.freeze()`` and ``gc.enable()``. Both halves are observable from any test body: the permanent
generation holds the session's objects, and the collector runs again for what tests allocate.
"""

from __future__ import annotations

import gc

import pytest

pytestmark = pytest.mark.unit


def test_the_collected_session_sits_in_the_permanent_generation() -> None:
    assert gc.get_freeze_count() > 1000, "collection_gc did not freeze the collected objects"


def test_the_collector_is_enabled_again_for_the_tests() -> None:
    assert gc.isenabled(), "collection_gc left the cyclic garbage collector disabled"
