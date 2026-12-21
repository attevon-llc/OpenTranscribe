"""One locked-accounts call keeps scanning until the page is full (RR13 FIX6-APP).

The panel listed locked accounts one Redis ``SCAN`` window at a time and dropped the unlocked
records of each window afterwards, so a keyspace of mostly failed-attempt counters (a test run
leaves about 11.5k) gave ~14 empty "Load more" pages before the first locked account.
Redis documents empty ``SCAN`` pages as normal (https://redis.io/docs/latest/commands/scan/),
so the listing, not the client, has to keep going.
"""

from __future__ import annotations

import json
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.auth import lockout
from app.auth import lockout_admin
from app.auth.lockout import LOCKOUT_PREFIX
from app.auth.lockout import LockoutRecord
from app.auth.lockout_store import InMemoryLockoutStore
from app.auth.process_auth_settings import publish_process_auth_setting

from .test_lockout_admin_listing import _FakeRedis


def _record(identifier: str, *, locked: bool) -> str:
    until = (datetime.now(UTC) + timedelta(minutes=10)).isoformat() if locked else None
    return json.dumps(
        LockoutRecord(
            identifier=identifier,
            failed_attempts=3,
            locked_until=until,
            first_failed_attempt=datetime.now(UTC).isoformat(),
            last_failed_attempt=datetime.now(UTC).isoformat(),
        ).to_dict()
    )


@pytest.fixture(autouse=True)
def _lockout_on():
    publish_process_auth_setting("account_lockout_enabled", True)
    yield
    publish_process_auth_setting("account_lockout_enabled", True)


def _use(monkeypatch, store) -> None:
    monkeypatch.setattr(lockout_admin, "_get_store", lambda **_kw: store)
    monkeypatch.setattr(lockout, "_get_store", lambda **_kw: store)


def _fill(store_data, unlocked: int, locked: int) -> None:
    # Locked identifiers sort last, so every earlier scan window holds only unlocked records.
    for i in range(unlocked):
        store_data[f"{LOCKOUT_PREFIX}a{i:05d}@x"] = _record(f"a{i:05d}@x", locked=False)
    for i in range(locked):
        store_data[f"{LOCKOUT_PREFIX}z{i:05d}@x"] = _record(f"z{i:05d}@x", locked=True)


def test_redis_listing_skips_windows_of_unlocked_records_in_one_call(monkeypatch):
    redis = _FakeRedis()
    _fill(redis.data, unlocked=450, locked=3)
    _use(monkeypatch, redis)

    page = lockout_admin.list_locked_accounts(None, 50)

    assert [a["identifier"] for a in page.accounts] == [f"z{i:05d}@x" for i in range(3)]
    assert page.next_cursor is None


def test_memory_listing_skips_windows_of_unlocked_records_in_one_call(monkeypatch):
    store = InMemoryLockoutStore()
    _fill(store._data, unlocked=450, locked=3)
    _use(monkeypatch, store)

    page = lockout_admin.list_locked_accounts(None, 50)

    assert len(page.accounts) == 3
    assert page.next_cursor is None


def test_a_full_page_still_returns_a_cursor_when_more_may_exist(monkeypatch):
    redis = _FakeRedis()
    _fill(redis.data, unlocked=120, locked=30)
    _use(monkeypatch, redis)

    first = lockout_admin.list_locked_accounts(None, 10)

    assert len(first.accounts) >= 10
    assert first.next_cursor is not None
    seen = {a["identifier"] for a in first.accounts}
    cursor: str | None = first.next_cursor
    while cursor is not None:
        page = lockout_admin.list_locked_accounts(cursor, 10)
        seen |= {a["identifier"] for a in page.accounts}
        cursor = page.next_cursor
    assert len(seen) == 30


def test_the_scan_budget_bounds_one_call_and_leaves_a_cursor(monkeypatch):
    redis = _FakeRedis()
    _fill(redis.data, unlocked=300, locked=1)
    _use(monkeypatch, redis)
    monkeypatch.setattr(lockout_admin, "_LISTING_SCAN_BUDGET", 100)

    page = lockout_admin.list_locked_accounts(None, 50)

    assert page.accounts == []
    assert page.next_cursor is not None


def test_redis_listing_keeps_every_key_a_scan_window_returned_beyond_the_limit(monkeypatch):
    # Redis documents COUNT as a hint: a SCAN round may return more keys than asked. The cursor
    # has already moved past all of them, so a page that keeps only the first `limit` keys never
    # lists the rest (GC14: 1 of 3 locked accounts shown, next_cursor null).
    redis = _FakeRedis(page_size=400)
    _fill(redis.data, unlocked=300, locked=3)
    _use(monkeypatch, redis)

    page = lockout_admin.list_locked_accounts(None, 10)

    assert [a["identifier"] for a in page.accounts] == [f"z{i:05d}@x" for i in range(3)]
    assert page.next_cursor is None


@pytest.mark.parametrize(("budget", "cursor"), [(20, "20"), (21, "30")])
def test_the_scan_budget_stops_at_exactly_the_records_examined(monkeypatch, budget, cursor):
    # Windows of 10 unlocked records: a budget of 20 is met by the second window, 21 needs a third.
    store = InMemoryLockoutStore()
    _fill(store._data, unlocked=100, locked=0)
    _use(monkeypatch, store)
    monkeypatch.setattr(lockout_admin, "_LISTING_SCAN_BUDGET", budget)

    page = lockout_admin.list_locked_accounts(None, 10)

    assert page.accounts == []
    assert page.next_cursor == cursor


def test_unreadable_records_count_toward_the_budget_and_add_up_across_windows(monkeypatch):
    # Each window of 10 holds 5 unreadable and 5 unlocked records; the budget of 20 is met by the
    # second window, and the page reports the unreadable records of BOTH windows.
    store = InMemoryLockoutStore()
    for window in range(4):
        for i in range(5):
            store._data[f"{LOCKOUT_PREFIX}w{window}-bad{i}@x"] = "{}"
            store._data[f"{LOCKOUT_PREFIX}w{window}-ok{i}@x"] = _record(
                f"w{window}-ok{i}@x", locked=False
            )
    _use(monkeypatch, store)
    monkeypatch.setattr(lockout_admin, "_LISTING_SCAN_BUDGET", 20)

    page = lockout_admin.list_locked_accounts(None, 10)

    assert page.next_cursor == "20"
    assert page.malformed == 10
