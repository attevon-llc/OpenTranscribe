"""``/metrics`` reports how much of the API's database pool is in use.

A request that needs a connection while every one is checked out waits up to the pool
timeout (30 s) and then fails. Under concurrent load that saturation, not slow SQL, is often
the cause of a latency cliff, and nothing exported it: the load-test runbook
(``scripts/bench/perf/load/README.md``) samples these gauges to tell the two apart.
"""

from __future__ import annotations

import re

import pytest

from app.core.config import settings
from app.db.base import engine


def _sample(body: str, name: str) -> float:
    match = re.search(rf"^{name} (\S+)$", body, re.MULTILINE)
    assert match is not None, f"{name} is not exported"
    return float(match.group(1))


@pytest.fixture
def scrape_on_the_app_pool(client):
    """Let ``/metrics`` take its session from the app's own pool, as it does in production.

    The scrape shares its request's session across the projections; the ``client`` fixture
    hands every route the test's savepoint session, which lives on the test engine. A scrape
    on that session never touches the app pool, so nothing refreshes the gauges and they keep
    whatever the last checkout left. The scrape's own connection is checked out when the page
    is rendered, so every sample includes it and the differences below are still the
    connections this test holds.
    """
    from app.db.base import get_db
    from app.main import app

    app.dependency_overrides.pop(get_db, None)
    return client


def test_metrics_report_the_pool_capacity(client):
    body = client.get("/metrics").text

    assert _sample(body, "db_pool_capacity") == settings.DB_POOL_SIZE + settings.DB_MAX_OVERFLOW


def test_checked_out_connections_follow_the_pool(scrape_on_the_app_pool):
    client = scrape_on_the_app_pool
    before = _sample(client.get("/metrics").text, "db_pool_checked_out")

    with engine.connect(), engine.connect():
        during = _sample(client.get("/metrics").text, "db_pool_checked_out")
    after = _sample(client.get("/metrics").text, "db_pool_checked_out")

    assert during == before + 2
    assert after == before


def test_the_gauge_follows_the_pool_that_replaces_a_disposed_one(scrape_on_the_app_pool):
    client = scrape_on_the_app_pool
    engine.dispose()  # what startup migrations do; the engine gets a fresh pool

    before = _sample(client.get("/metrics").text, "db_pool_checked_out")
    with engine.connect(), engine.connect():
        during = _sample(client.get("/metrics").text, "db_pool_checked_out")

    assert during == before + 2


def test_connection_hold_time_is_observed_per_request_route(client, monkeypatch):
    import itertools

    import pytest
    from prometheus_client import REGISTRY

    from app.core import db_metrics

    # A clock that advances 0.25 s per reading: checkout reads it once, checkin once.
    ticks = itertools.count(step=0.25)
    monkeypatch.setattr(db_metrics.time, "perf_counter", lambda: next(ticks))
    token = db_metrics.start_request_counter()
    try:
        with engine.connect():
            pass
        db_metrics.observe_request_connection_hold("/hold-test")
    finally:
        db_metrics.reset(token)

    total = REGISTRY.get_sample_value("db_connection_hold_seconds_sum", {"route": "/hold-test"})
    assert total == pytest.approx(0.25)
