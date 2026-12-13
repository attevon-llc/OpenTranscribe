"""Remove the lockout records a pytest run left in the stack's Redis.

Every failed login for a distinct identifier writes a ``lockout:*`` key, and the Redis behind the
stack under test outlives the run. Runs left about 11.5k of them, which buried the admin
"Locked accounts" panel's few real rows under pages of failed-attempt counters (RR13).

The controller process snapshots the keys that exist before the run and, when the run ends,
unlinks the ones that appeared meanwhile. Controller only: with xdist the workers are still
running while one of them finishes, and a worker deleting keys another worker's test is reading
would be a race. Keys that existed before the run are never touched. Best effort, bounded, and
silent when Redis is not reachable (a unit-only run on a host with no stack has nothing to clean).

Redis ``SCAN`` and ``UNLINK`` semantics: https://redis.io/docs/latest/commands/scan/ and
https://redis.io/docs/latest/commands/unlink/.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
import redis

from app.auth.lockout import LOCKOUT_PREFIX

logger = logging.getLogger(__name__)

_SCAN_COUNT = 1000
_UNLINK_CHUNK = 500
_SNAPSHOT_KEY: pytest.StashKey[set[str]] = pytest.StashKey()


def _is_worker(config: pytest.Config) -> bool:
    return hasattr(config, "workerinput")


def _redis_client() -> Any | None:
    from app.auth.lockout_store import _get_redis_client

    return _get_redis_client()


def lockout_keys(client: Any) -> set[str]:
    """Every ``lockout:*`` key in ``client``'s Redis (cursor scan, never ``KEYS``)."""
    return {str(k) for k in client.scan_iter(match=f"{LOCKOUT_PREFIX}*", count=_SCAN_COUNT)}


def remove_keys(client: Any, keys: set[str]) -> int:
    """Unlink ``keys`` in bounded chunks; return how many were given to Redis."""
    ordered = sorted(keys)
    for start in range(0, len(ordered), _UNLINK_CHUNK):
        client.unlink(*ordered[start : start + _UNLINK_CHUNK])
    return len(ordered)


def pytest_sessionstart(session: pytest.Session) -> None:
    if _is_worker(session.config):
        return
    client = _redis_client()
    if client is None:
        return
    try:
        session.config.stash[_SNAPSHOT_KEY] = lockout_keys(client)
    except (redis.RedisError, OSError) as e:
        logger.warning("lockout residue: could not snapshot the keys before the run: %s", e)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    before = session.config.stash.get(_SNAPSHOT_KEY, None)
    if before is None or _is_worker(session.config):
        return
    client = _redis_client()
    if client is None:
        return
    try:
        left = lockout_keys(client) - before
        removed = remove_keys(client, left)
    except (redis.RedisError, OSError) as e:
        logger.warning("lockout residue: could not remove the keys this run left: %s", e)
        return
    if removed:
        logger.info("lockout residue: removed %d lockout key(s) this run left", removed)
