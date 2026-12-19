"""Collection plugin: no cyclic garbage collection while collecting, then freeze what was collected.

Collecting the suite builds about 72,000 items and their fixture closures, and every one of those
objects survives to the end of the session. CPython's generational collector still re-scans them
on every full collection, during collection and during the run. Python's ``gc`` documentation
gives the standard tool for long-lived objects made at start-up: ``gc.freeze()`` "moves all the
objects tracked by the garbage collector to a permanent generation, i.e. ignore them in all the
future collections" (https://docs.python.org/3/library/gc.html#gc.freeze), after a ``gc.collect()``
so no garbage made during start-up is frozen with them (the documented "collect, then freeze"
order). Collection runs with the collector off (``gc.disable()``) and turns it back on at the end.

Measured on this host, ``pytest --collect-only -n0`` over the whole tree: 58 s wall with the
default collector, 50 s with it off (2026-12-18). The frozen generation also shortens every full
collection a worker makes while it runs tests. Selection, order and results are unchanged; the
hook touches only the garbage collector.
"""

from __future__ import annotations

import gc
from collections.abc import Generator
from typing import Any

import pytest


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_collection(session: pytest.Session) -> Generator[None, Any, Any]:
    """Collect with the cyclic collector off; then collect once, freeze the survivors, re-enable."""
    del session
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        return (yield)
    finally:
        gc.collect()
        gc.freeze()
        if was_enabled:
            gc.enable()
