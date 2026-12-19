"""Shared in-memory Redis fakes: model only the commands a test needs."""


class RedisDownExceptFor:
    """Base for fakes: every command the subclass does not define behaves like an unreachable Redis.

    Callers then take their documented outage fallback (they catch ``redis.RedisError``) instead of
    failing with an AttributeError on an unmodelled command such as ``zrem``.
    """

    def __getattr__(self, name):
        from redis.exceptions import ConnectionError as RedisConnectionError

        def _down(*_args, **_kwargs):
            raise RedisConnectionError(f"fake redis: {name} unavailable")

        return _down


class DictRedis:
    """``exists``, ``get``, ``setex`` and ``delete`` over a dict, and a ``zrem`` that removes nothing."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    def exists(self, key: str) -> int:
        return 1 if key in self.store else 0

    def get(self, key: str) -> str | None:
        return self.store.get(key)

    def setex(self, key: str, _ttl: int, value: str) -> None:
        self.store[key] = value

    def delete(self, *keys: str) -> int:
        return sum(1 for key in keys if self.store.pop(key, None) is not None)

    def zrem(self, *_args: object) -> int:
        return 0
