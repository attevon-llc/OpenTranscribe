"""The continuation task: single flight by lease, ids-only messages, countdown scheduling.

The lease's Redis semantics (token-checked renew and release) are redis-py's own and are
exercised against a real Redis in ``tests/integration/test_voiceprint_upgrade_lease_redis.py``.
Here the lock is a stand-in so the task's DECISIONS are visible.
"""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field

import pytest

from app.services.voiceprint_upgrade.runner import StepOutcome
from app.tasks.voiceprint_upgrade import step as step_mod

pytestmark = pytest.mark.unit


@dataclass
class FakeLock:
    extended: list[tuple[float, bool]] = field(default_factory=list)
    released: bool = False

    def reacquire(self):
        return True

    def extend(self, seconds, replace_ttl=False):
        self.extended.append((seconds, replace_ttl))

    def release(self):
        self.released = True


@pytest.fixture
def sent(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(step_mod, "get_redis", lambda: object())
    monkeypatch.setattr(
        step_mod.voiceprint_upgrade_step, "apply_async", lambda **kw: calls.append(kw)
    )
    return calls


def test_a_second_chain_stands_down_without_running(monkeypatch, sent):
    monkeypatch.setattr(step_mod, "_take_lease", lambda client, run, token: None)
    monkeypatch.setattr(step_mod, "run_one_step", lambda run: pytest.fail("must not run"))
    assert step_mod.voiceprint_upgrade_step.run("run-1")["status"] == "standing_down"
    assert sent == []


def test_a_unit_reschedules_itself_with_ids_only_and_keeps_the_lease_past_the_pause(
    monkeypatch, sent
):
    lock = FakeLock()
    monkeypatch.setattr(step_mod, "_take_lease", lambda client, run, token: (lock, "tok"))
    monkeypatch.setattr(step_mod, "run_one_step", lambda run: StepOutcome(12.0, "embed_1"))
    result = step_mod.voiceprint_upgrade_step.run("run-1")
    assert result["status"] == "continued"
    assert sent == [{"args": ["run-1", "tok"], "countdown": 12.0}]
    assert lock.extended == [(12.0 + step_mod.LEASE_TTL, True)] and not lock.released


def test_an_ended_chain_releases_the_lease(monkeypatch, sent):
    lock = FakeLock()
    monkeypatch.setattr(step_mod, "_take_lease", lambda client, run, token: (lock, "tok"))
    monkeypatch.setattr(step_mod, "run_one_step", lambda run: StepOutcome(None, "finish"))
    assert step_mod.voiceprint_upgrade_step.run("run-1")["status"] == "idle"
    assert lock.released and sent == []


class DictRedis:
    def __init__(self):
        self.keys: dict[str, int] = {}

    def exists(self, key):
        return key in self.keys

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.keys:
            return None
        self.keys[key] = ex
        return True

    def ttl(self, key):
        return self.keys.get(key, -2)

    def delete(self, key):
        self.keys.pop(key, None)


@dataclass
class _Run:
    uuid: str = "run-9"
    state: str = "running"


def test_the_watchdog_requeues_only_after_the_lease_stayed_absent(monkeypatch, sent):
    from app.services.voiceprint_upgrade import repository as repo

    fake = DictRedis()
    monkeypatch.setattr(step_mod, "get_redis", lambda: fake)
    monkeypatch.setattr(repo, "open_run", lambda db: _Run())
    monkeypatch.setattr(step_mod, "session_scope", _null_scope)
    assert step_mod.voiceprint_upgrade_watchdog.run()["status"] == "watching"
    assert sent == []
    # The absence marker has aged past the window (TTL left <= 2 x lease TTL).
    fake.keys[step_mod._WATCHDOG_KEY.format(run="run-9")] = step_mod.WATCHDOG_ABSENT_S
    assert step_mod.voiceprint_upgrade_watchdog.run()["status"] == "requeued"
    assert sent == [{"args": ["run-9"]}]


def test_the_watchdog_leaves_a_live_lease_alone(monkeypatch, sent):
    from app.services.voiceprint_upgrade import repository as repo

    fake = DictRedis()
    fake.keys[step_mod.lease_key("run-9")] = 300
    monkeypatch.setattr(step_mod, "get_redis", lambda: fake)
    monkeypatch.setattr(repo, "open_run", lambda db: _Run())
    monkeypatch.setattr(step_mod, "session_scope", _null_scope)
    assert step_mod.voiceprint_upgrade_watchdog.run()["status"] == "alive" and sent == []


class _null_scope:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False
