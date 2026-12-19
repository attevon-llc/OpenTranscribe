"""Shared in-memory Redis fakes: model only the commands a test needs."""

import time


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


class QueueDepthsPipeline:
    """A redis-py pipeline double for the queue-depth snapshot: records each command in order.

    ``execute()`` answers each command with its own type, as a real pipeline does: LLEN -> int,
    LINDEX -> None on an empty list, HGETALL -> the unacked dict, ZRANGE -> ``(tag, delivery
    time)`` pairs, every one delivered just now.
    """

    def __init__(self, llen_map: dict[str, int], unacked_values: list):
        self.commands: list[tuple[str, str]] = []
        self._llen_map = llen_map
        self._unacked_values = unacked_values

    def llen(self, key):
        self.commands.append(("llen", key))
        return self

    def lindex(self, key, index):
        self.commands.append(("lindex", key))
        return self

    def hgetall(self, key):
        self.commands.append(("hgetall", key))
        return self

    def zrange(self, key, start, end, withscores=False):
        self.commands.append(("zrange", key))
        return self

    def execute(self) -> list[int | list | dict | None]:
        unacked = {f"tag-{i}": value for i, value in enumerate(self._unacked_values)}
        results: list[int | list | dict | None] = []
        for cmd, key in self.commands:
            if cmd == "llen":
                results.append(self._llen_map.get(key, 0))
            elif cmd == "lindex":
                results.append(None)
            elif cmd == "hgetall":
                results.append(unacked)
            else:
                results.append([(tag, time.time()) for tag in unacked])
        return results
