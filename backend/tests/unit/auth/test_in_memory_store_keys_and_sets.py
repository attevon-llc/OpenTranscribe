"""``InMemoryStore`` prefix scan and set operations (mutation run: 33 mutants had no test).

The fallback store mirrors the slice of the Redis API the token-revocation and session
planes use (``keys``, ``sadd``, ``srem``, ``smembers``). No selected test ran any of them,
so a wrong return count, a set that kept a removed member, or an expired key listed by a
prefix scan changed nothing the suite could see. Pure: no Redis, no database.
"""

from __future__ import annotations

import json
import time

from app.auth.session import InMemoryStore


class TestKeys:
    def test_a_trailing_star_is_a_prefix_match(self):
        store = InMemoryStore()
        store.set("sess:a", "1")
        store.set("sess:b", "2")
        store.set("other:c", "3")

        assert sorted(store.keys("sess:*")) == ["sess:a", "sess:b"]

    def test_an_expired_key_is_not_listed_and_a_live_ttl_one_is(self):
        store = InMemoryStore()
        store.set("p:live", "1", ex=3600)
        store.set("p:forever", "1")
        store._data["p:dead"] = ("1", time.time() - 10)

        assert sorted(store.keys("p:*")) == ["p:forever", "p:live"]

    def test_a_key_expiring_exactly_now_is_still_listed(self, monkeypatch):
        import app.auth.session as session_module

        class _Frozen:
            @staticmethod
            def now(tz=None):
                from datetime import UTC
                from datetime import datetime

                return datetime.fromtimestamp(1000.0, UTC)

        monkeypatch.setattr(session_module, "datetime", _Frozen)
        store = InMemoryStore()
        store._data["p:edge"] = ("1", 1000.0)

        assert store.keys("p:*") == ["p:edge"]


class TestSets:
    def test_sadd_counts_only_new_members(self):
        store = InMemoryStore()

        assert store.sadd("s", "a", "b") == 2
        assert store.sadd("s", "b", "c") == 1
        assert store.sadd("s", "a") == 0
        assert store.smembers("s") == {"a", "b", "c"}

    def test_sadd_persists_the_set_as_json_without_expiry(self):
        store = InMemoryStore()
        store.sadd("s", "x")

        value, expire_at = store._data["s"]
        assert json.loads(value) == ["x"]
        assert expire_at is None

    def test_srem_counts_only_present_members_and_keeps_the_rest(self):
        store = InMemoryStore()
        store.sadd("s", "a", "b", "c")

        assert store.srem("s", "a", "zzz") == 1
        assert store.smembers("s") == {"b", "c"}

    def test_srem_of_the_last_member_deletes_the_key(self):
        store = InMemoryStore()
        store.sadd("s", "a")

        assert store.srem("s", "a") == 1
        assert "s" not in store._data
        assert store.get("s") is None

    def test_srem_on_a_missing_key_removes_nothing(self):
        assert InMemoryStore().srem("nope", "a") == 0

    def test_smembers_of_a_missing_key_is_an_empty_set(self):
        assert InMemoryStore().smembers("nope") == set()
