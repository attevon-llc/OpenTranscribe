"""``tenant_space`` is read from Postgres once per generation, and a bump forces a reread."""

from __future__ import annotations

import uuid

import pytest
from redis.exceptions import RedisError

from app.services.search import tenant_space_cache as cache
from app.services.search.space_queries import TenantSpace

pytestmark = pytest.mark.unit


def _space(key: str = "space-a", generation: int = 0) -> TenantSpace:
    return TenantSpace(7, True, 1, uuid.uuid4(), key, {}, None, generation)


class FakeRedis:
    def __init__(self):
        self.counters: dict[str, int] = {}
        self.down = False

    def get(self, key):
        if self.down:
            raise RedisError("down")
        return self.counters.get(key)

    def incr(self, key):
        self.counters[key] = self.counters.get(key, 0) + 1
        return self.counters[key]


def _key_of(found: TenantSpace | None) -> str:
    assert found is not None
    return found.space_key


@pytest.fixture
def redis_and_loader(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: fake)
    monkeypatch.setattr("app.core.redis.get_redis", lambda: fake)
    cache.reset_cache()
    calls: list[int | None] = []
    rows = {"current": _space("space-a")}

    def loader(org):
        calls.append(org)
        return rows["current"]

    yield fake, loader, calls, rows
    cache.reset_cache()


def test_one_read_per_generation(redis_and_loader):
    _, loader, calls, _ = redis_and_loader
    for _ in range(5):
        assert _key_of(cache.resolve_tenant_space(7, loader=loader)) == "space-a"
    assert calls == [7]


def test_a_generation_bump_forces_a_reread(redis_and_loader):
    _, loader, calls, rows = redis_and_loader
    cache.resolve_tenant_space(7, loader=loader)
    rows["current"] = _space("space-b", generation=1)
    assert cache.bump_generation(7) == 1
    assert _key_of(cache.resolve_tenant_space(7, loader=loader)) == "space-b"
    assert calls == [7, 7]


def test_a_bump_for_another_tenant_does_not_invalidate(redis_and_loader):
    _, loader, calls, _ = redis_and_loader
    cache.resolve_tenant_space(7, loader=loader)
    cache.bump_generation(8)
    cache.resolve_tenant_space(7, loader=loader)
    assert calls == [7]


def test_personal_and_organization_counters_are_separate_keys(redis_and_loader):
    fake, loader, _, _ = redis_and_loader
    cache.bump_generation(None)
    cache.bump_generation(7)
    assert set(fake.counters) == {
        "tenant_space_generation:personal",
        "tenant_space_generation:7",
    }


def test_a_redis_outage_caches_nothing(redis_and_loader):
    fake, loader, calls, _ = redis_and_loader
    fake.down = True
    cache.resolve_tenant_space(7, loader=loader)
    cache.resolve_tenant_space(7, loader=loader)
    assert calls == [7, 7]
    fake.down = False
    cache.resolve_tenant_space(7, loader=loader)
    cache.resolve_tenant_space(7, loader=loader)
    assert calls == [7, 7, 7]
