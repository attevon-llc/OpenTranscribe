"""The upgrade's run lease against a real Redis: one chain per run, token-checked adoption.

Pending wave run (needs the stack's Redis; the gate's integration phase exports REDIS_*).
"""

from __future__ import annotations

import os
import uuid

import pytest
import redis

from app.tasks.voiceprint_upgrade import step as step_mod
from tests.fixtures.stack_preflight import stack_port

pytestmark = pytest.mark.integration


@pytest.fixture
def client():
    conn = redis.Redis(
        host=os.environ.get("REDIS_HOST", "localhost"),
        port=int(stack_port("REDIS_PORT") or 0),
        password=os.environ.get("REDIS_PASSWORD") or None,
        socket_timeout=5,
    )
    run = f"lease-test-{uuid.uuid4().hex}"
    yield conn, run
    conn.delete(step_mod.lease_key(run))


def test_only_one_chain_holds_a_run(client):
    conn, run = client
    first = step_mod._take_lease(conn, run, None)
    assert first is not None
    assert step_mod._take_lease(conn, run, None) is None, "a second chain took a held run"
    lock, token = first
    assert step_mod._take_lease(conn, run, token) is not None, "the chain lost its own lease"
    assert step_mod._take_lease(conn, run, "someone-else") is None
    lock.extend(60 + step_mod.LEASE_TTL, replace_ttl=True)
    assert conn.ttl(step_mod.lease_key(run)) > step_mod.LEASE_TTL
    lock.release()
    assert step_mod._take_lease(conn, run, None) is not None, "a released run cannot restart"
