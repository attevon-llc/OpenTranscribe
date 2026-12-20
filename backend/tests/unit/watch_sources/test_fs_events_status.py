"""The watch-mode status shared through Redis: TTL'd, per source, and best-effort on every failure."""

from __future__ import annotations

import json

import pytest
from redis.exceptions import RedisError

from app.services.watch_sources.fs_events import status

pytestmark = pytest.mark.unit


class _Redis:
    def __init__(self, fail: bool = False):
        self.data: dict[str, tuple[str, int | None]] = {}
        self.fail = fail

    def _maybe(self):
        if self.fail:
            raise RedisError("down")

    def setex(self, key, ttl, value):
        self._maybe()
        self.data[key] = (value, ttl)

    def delete(self, key):
        self._maybe()
        self.data.pop(key, None)

    def mget(self, keys):
        self._maybe()
        return [self.data.get(k, (None, None))[0] for k in keys]


@pytest.fixture
def redis_(monkeypatch):
    r = _Redis()
    monkeypatch.setattr(status, "_client", lambda: r)
    return r


def test_publish_stores_the_payload_under_the_source_key_with_a_ttl(redis_):
    assert status.publish(7, {"mode": status.MODE_NATIVE}) is True

    value, ttl = redis_.data[f"{status.KEY_PREFIX}7"]
    assert json.loads(value) == {"mode": "native"} and ttl == status.DEFAULT_TTL_SECONDS


def test_a_refresh_can_set_its_own_ttl(redis_):
    status.publish(7, {"mode": status.MODE_POLLING}, ttl=30)

    assert redis_.data[f"{status.KEY_PREFIX}7"][1] == 30


def test_get_returns_a_published_status_and_none_for_an_unwatched_source(redis_):
    status.publish(7, {"mode": status.MODE_POLLING})

    assert status.get(7) == {"mode": "polling"}
    assert status.get(8) is None


def test_get_many_omits_expired_and_corrupt_entries(redis_):
    status.publish(1, {"mode": "native"})
    redis_.data[f"{status.KEY_PREFIX}2"] = ("{not json", 5)
    redis_.data[f"{status.KEY_PREFIX}3"] = ('["a list"]', 5)

    assert status.get_many([1, 2, 3, 4]) == {1: {"mode": "native"}}


def test_get_many_of_nothing_never_asks_redis(monkeypatch):
    monkeypatch.setattr(status, "_client", lambda: pytest.fail("no client for an empty read"))

    assert status.get_many([]) == {}


def test_clear_removes_only_that_source(redis_):
    status.publish(1, {"mode": "native"})
    status.publish(2, {"mode": "native"})

    assert status.clear(1) is True
    assert status.get(1) is None and status.get(2) == {"mode": "native"}


def test_an_unserialisable_payload_is_refused_without_raising(redis_):
    class Weird:
        def __str__(self):
            raise ValueError("no")

    assert status.publish(1, {"x": Weird()}) is False
    assert redis_.data == {}


def test_every_operation_degrades_when_redis_is_down(monkeypatch):
    broken = _Redis(fail=True)
    monkeypatch.setattr(status, "_client", lambda: broken)

    assert status.publish(1, {"mode": "native"}) is False
    assert status.clear(1) is False
    assert status.get_many([1]) == {}
    assert status.get(1) is None


def test_with_no_client_at_all_every_operation_degrades(monkeypatch):
    monkeypatch.setattr(status, "_client", lambda: None)

    assert (status.publish(1, {}), status.clear(1), status.get_many([1])) == (False, False, {})


def test_the_modes_are_distinct_strings_the_ui_can_switch_on():
    modes = [status.MODE_NATIVE, status.MODE_POLLING, status.MODE_ERROR, status.MODE_UNAVAILABLE]

    assert len(set(modes)) == 4
