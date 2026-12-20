"""Engine affinity: a job is found on the engine that holds it; Redis trouble means "not known"."""

from __future__ import annotations

import logging

import pytest
import redis

from app.engine_client import affinity

pytestmark = pytest.mark.unit


class _Redis:
    def __init__(self, fail=False):
        self.data, self.ttls, self.fail = {}, {}, fail

    def set(self, key, value, ex=None):
        if self.fail:
            raise redis.RedisError("down")
        self.data[key], self.ttls[key] = value, ex

    def get(self, key):
        if self.fail:
            raise redis.RedisError("down")
        return self.data.get(key)


@pytest.fixture
def store(monkeypatch):
    r = _Redis()
    monkeypatch.setattr(affinity, "_redis", lambda: r)
    return r


def test_the_holder_is_the_engine_the_job_was_submitted_to(store):
    affinity.remember("job-1", "engine-b:50051")

    assert affinity.holder("job-1") == "engine-b:50051"
    assert store.ttls[f"{affinity.KEY_PREFIX}job-1"] == affinity.TTL_S


def test_two_jobs_on_two_engines_do_not_mix(store):
    affinity.remember("job-1", "engine-a:1")
    affinity.remember("job-2", "engine-b:1")

    assert (affinity.holder("job-1"), affinity.holder("job-2")) == ("engine-a:1", "engine-b:1")


def test_an_unknown_or_gone_job_has_no_holder_so_the_dispatcher_picks(store):
    assert affinity.holder("never-seen") is None


def test_bytes_from_redis_are_decoded(store):
    store.data[f"{affinity.KEY_PREFIX}job-1"] = b"engine-a:1"

    assert affinity.holder("job-1") == "engine-a:1"


def test_an_empty_job_id_is_neither_stored_nor_read(store):
    affinity.remember("", "engine-a:1")

    assert store.data == {}
    assert affinity.holder("") is None


def test_a_redis_failure_on_write_is_logged_and_never_raised(monkeypatch, caplog):
    monkeypatch.setattr(affinity, "_redis", lambda: _Redis(fail=True))

    with caplog.at_level(logging.WARNING):
        affinity.remember("job-1", "engine-a:1")

    assert "job job-1: engine affinity not recorded" in caplog.text


def test_a_redis_failure_on_read_is_not_known_not_an_error(monkeypatch, caplog):
    monkeypatch.setattr(affinity, "_redis", lambda: _Redis(fail=True))

    with caplog.at_level(logging.WARNING):
        assert affinity.holder("job-1") is None

    assert "engine affinity unreadable" in caplog.text
