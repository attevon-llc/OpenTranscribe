"""``summary_in_flight``: a summary counts as running only while its mark is fresh and active."""

from __future__ import annotations

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from app.services.summaries import summary_in_flight as module
from app.services.summaries.summary_in_flight import SUMMARY_IN_FLIGHT_MAX_AGE_S
from app.services.summaries.summary_in_flight import summary_in_flight

pytestmark = pytest.mark.unit

NOW = 1_000_000.0


def _status(state: str | None, at: float = NOW) -> dict:
    tasks = {} if state is None else {"summary": {"state": state, "at": at}}
    return {"run_at": NOW, "tasks": tasks}


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("queued", True),
        ("started", True),
        ("done", False),
        ("failed", False),
        ("skipped", False),
        (None, False),
    ],
)
def test_only_queued_and_started_count(
    monkeypatch: pytest.MonkeyPatch, state: str | None, expected: bool
) -> None:
    monkeypatch.setattr(module, "read_status", lambda _id: _status(state))
    assert summary_in_flight(1, now=NOW + 5) is expected


def test_a_stale_mark_does_not_block_a_new_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker that died with the file marked started must not block for the hash's two days."""
    monkeypatch.setattr(module, "read_status", lambda _id: _status("started"))
    assert summary_in_flight(1, now=NOW + SUMMARY_IN_FLIGHT_MAX_AGE_S - 1) is True
    assert summary_in_flight(1, now=NOW + SUMMARY_IN_FLIGHT_MAX_AGE_S + 1) is False


def test_redis_trouble_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """A duplicate summary is a cost; refusing every summary because Redis is down is an outage."""

    def boom(_id: int) -> dict:
        raise RedisConnectionError("down")

    monkeypatch.setattr(module, "read_status", boom)
    assert summary_in_flight(1) is False
