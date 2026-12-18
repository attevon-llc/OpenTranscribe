"""The run's lockout residue is removed, and only the run's (RR13 FIX6-APP)."""

from __future__ import annotations

from fixtures import lockout_residue

from app.auth.lockout import LOCKOUT_PREFIX


class _Redis:
    def __init__(self, keys: list[str]) -> None:
        self.keys = set(keys)
        self.unlink_calls: list[int] = []

    def scan_iter(self, match: str, count: int):
        prefix = match.rstrip("*")
        yield from sorted(k for k in self.keys if k.startswith(prefix))

    def unlink(self, *keys: str) -> int:
        self.unlink_calls.append(len(keys))
        self.keys -= set(keys)
        return len(keys)


def test_only_keys_that_appeared_during_the_run_are_removed():
    redis = _Redis([f"{LOCKOUT_PREFIX}old@x", "celery-task-meta-1"])
    before = lockout_residue.lockout_keys(redis)
    redis.keys |= {f"{LOCKOUT_PREFIX}new{i}@x" for i in range(3)}

    left = lockout_residue.lockout_keys(redis) - before
    removed = lockout_residue.remove_keys(redis, left)

    assert removed == 3
    assert redis.keys == {f"{LOCKOUT_PREFIX}old@x", "celery-task-meta-1"}


def test_removal_is_chunked():
    keys = {f"{LOCKOUT_PREFIX}u{i:05d}@x" for i in range(1200)}
    redis = _Redis(sorted(keys))

    lockout_residue.remove_keys(redis, keys)

    assert redis.unlink_calls == [500, 500, 200]
    assert redis.keys == set()
