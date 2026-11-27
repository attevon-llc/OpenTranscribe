"""The outbox row ``spool_event`` writes, the spool's own pool, and the background drainer.

No database: the row values are built by a pure function, the pool is inspected without
connecting, and the drainer runs against a stand-in relay.
"""

from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy.pool import QueuePool

from app.core import constants
from app.services import audit_spool
from app.services.audit_outbox import RelayResult


def _event() -> dict:
    return {
        "timestamp": "2026-11-05T10:00:00+00:00",
        "request_id": "r1",
        "event_type": "auth.logout",
        "outcome": "success",
        "user_id": 3,
        "details": {"n": 1},
    }


def test_the_row_carries_the_event_unchanged_and_says_its_line_is_written():
    values = audit_spool.spool_values(_event())

    assert values["event_type"] == "auth.logout"
    assert values["payload"] == _event(), "the payload is exactly the document the sink gets"
    assert values["line_written"] is True
    assert str(values["event_uuid"]), "a fresh uuid names the sink document"


def test_the_row_is_json_safe_for_a_non_json_detail_value():
    from datetime import UTC
    from datetime import datetime

    event = {**_event(), "details": {"when": datetime(2026, 1, 1, tzinfo=UTC)}}

    assert isinstance(audit_spool.spool_values(event)["payload"]["details"]["when"], str)


def test_the_spool_has_its_own_small_bounded_pool():
    kwargs = audit_spool.spool_engine_kwargs()

    assert kwargs["pool_size"] == constants.AUDIT_SPOOL_POOL_SIZE
    assert kwargs["max_overflow"] == constants.AUDIT_SPOOL_MAX_OVERFLOW
    assert kwargs["pool_timeout"] == constants.AUDIT_SPOOL_TIMEOUT_SECONDS
    from app.db.base import engine as request_engine

    spool = audit_spool.spool_engine()
    assert isinstance(spool.pool, QueuePool)
    assert spool.pool.size() == constants.AUDIT_SPOOL_POOL_SIZE
    assert spool is not request_engine and spool.pool is not request_engine.pool


class _Relay:
    """A relay-pass stand-in. Passes block until ``release`` is set; ``claimed`` is what the
    pass reports (a full batch means more is due)."""

    def __init__(self) -> None:
        self.passes = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.raises = False
        self.claimed = 0
        self.drainer = audit_spool.Drainer(self)

    def __call__(self) -> RelayResult:
        self.passes += 1
        self.entered.set()
        self.release.wait(5)
        if self.raises:
            raise RuntimeError("database went away")
        return RelayResult(claimed=self.claimed)


def _until(condition, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def relay():
    fake = _Relay()
    yield fake
    fake.release.set()
    fake.drainer.close()


def test_a_wake_runs_a_relay_pass_off_the_calling_thread(relay):
    relay.release.set()
    relay.drainer.wake()

    assert _until(lambda: relay.passes == 1)


def test_wakes_that_arrive_during_a_pass_coalesce_into_one_more_pass(relay):
    relay.drainer.wake()
    assert relay.entered.wait(5)

    for _ in range(50):
        relay.drainer.wake()
    relay.release.set()

    assert _until(lambda: relay.passes == 2)
    assert not _until(lambda: relay.passes > 2, 0.3), "50 wakes during a pass cost one more pass"


def test_a_full_batch_continues_but_one_wake_is_bounded(relay):
    from app.services.audit_outbox import MAX_PASSES_PER_RUN

    relay.release.set()
    relay.claimed = constants.AUDIT_OUTBOX_BATCH_SIZE
    relay.drainer.wake()

    assert _until(lambda: relay.passes == MAX_PASSES_PER_RUN)
    assert not _until(lambda: relay.passes > MAX_PASSES_PER_RUN, 0.3), (
        "a deep backlog continues on the next wake or beat"
    )


def test_a_relay_failure_does_not_stop_the_drainer(relay):
    relay.release.set()
    relay.raises = True
    relay.drainer.wake()
    assert _until(lambda: relay.passes == 1)

    relay.raises = False
    relay.drainer.wake()

    assert _until(lambda: relay.passes == 2)


def test_a_forked_child_starts_its_own_drainer_thread(relay):
    relay.release.set()
    relay.drainer.wake()
    assert _until(lambda: relay.passes == 1)
    parent_thread = relay.drainer.thread

    relay.drainer.reset_after_fork()
    relay.drainer.wake()

    assert _until(lambda: relay.passes == 2)
    assert relay.drainer.thread is not parent_thread
