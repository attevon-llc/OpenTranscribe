"""One unreadable lockout record must not take the admin locked-accounts list down.

Wave Dec-13 found ``GET /api/admin/locked-accounts`` answering 500 with
``LockoutRecord.__init__() missing 1 required positional argument: 'identifier'``: a ``{}``
value under a ``lockout:`` key (written by ``tests/integration/erasure_receipt_world.py`` into
the stack's real Redis) made every page of the listing fail, so User Management showed "Could
not read lockout state" for every account.

The reader now skips such a record, logs it (masked) and COUNTS it, and the count reaches the
response, so the operator sees "N records could not be read" rather than a listing that looks
complete. A corrupt record is never turned into an "unlocked" row.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest

from app.auth import lockout
from app.auth import lockout_admin
from app.auth.lockout import LOCKOUT_PREFIX
from app.auth.lockout import LockoutRecord
from app.auth.lockout_store import InMemoryLockoutStore
from app.auth.process_auth_settings import publish_process_auth_setting
from app.auth.utils import mask_identifier

#: Every malformed shape the store can hold: the observed ``{}``, a record missing its
#: identifier among other fields, a key the dataclass does not know, a non-object JSON value,
#: text that is not JSON, and a lock time that is not an ISO timestamp.
MALFORMED = {
    "empty@x": "{}",
    "noident@x": json.dumps({"failed_attempts": 3, "locked_until": None}),
    "extra@x": json.dumps({"identifier": "extra@x", "bogus_field": 1}),
    "list@x": "[1, 2]",
    "text@x": "not json",
    "badtime@x": json.dumps({"identifier": "badtime@x", "locked_until": "yesterday"}),
}


class _ScanRedis:
    """GET/SET/SCAN/MGET, the calls the listing makes; not an ``InMemoryLockoutStore``."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def get(self, key: str) -> Any:
        return self.data.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value

    def scan(self, cursor: int = 0, match: str = "*", count: int = 10) -> tuple[int, list[Any]]:
        keys = sorted(k for k in self.data if k.startswith(match.rstrip("*")))
        batch = keys[cursor : cursor + count]
        nxt = cursor + count
        return (nxt if nxt < len(keys) else 0), batch

    def mget(self, keys: list[str]) -> list[Any]:
        return [self.data.get(k) for k in keys]


@pytest.fixture(autouse=True)
def _lockout_on():
    publish_process_auth_setting("account_lockout_enabled", True)
    yield
    publish_process_auth_setting("account_lockout_enabled", True)


@pytest.fixture(params=["memory", "redis"])
def store(request, monkeypatch) -> Any:
    chosen: Any = InMemoryLockoutStore() if request.param == "memory" else _ScanRedis()
    monkeypatch.setattr(lockout_admin, "_get_store", lambda **_kw: chosen)
    monkeypatch.setattr(lockout, "_get_store", lambda **_kw: chosen)
    return chosen


def _locked(identifier: str) -> str:
    until = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    record = LockoutRecord(identifier=identifier, failed_attempts=5, locked_until=until)
    return json.dumps(record.to_dict())


def _seed_mixed(store: Any) -> None:
    store.set(f"{LOCKOUT_PREFIX}a@x", _locked("a@x"))
    for identifier, raw in MALFORMED.items():
        store.set(f"{LOCKOUT_PREFIX}{identifier}", raw)
    store.set(f"{LOCKOUT_PREFIX}z@x", _locked("z@x"))


def test_the_scan_returns_the_valid_records_and_counts_each_malformed_one(store) -> None:
    _seed_mixed(store)

    scan = lockout_admin.iter_lockout_records(None, 50)

    assert [r.identifier for r in scan.records] == ["a@x", "z@x"]
    assert scan.malformed == len(MALFORMED)
    assert scan.next_cursor is None


def test_the_listing_keeps_the_valid_locked_accounts_and_reports_the_skips(store) -> None:
    _seed_mixed(store)

    page = lockout_admin.list_locked_accounts(limit=50)

    assert [a["identifier"] for a in page.accounts] == ["a@x", "z@x"]
    assert all(a["is_locked"] for a in page.accounts)
    assert page.malformed == len(MALFORMED)


def test_a_malformed_record_is_never_listed_as_an_unlocked_account(store) -> None:
    """Fail closed: with ``include_unlocked`` the corrupt rows must not appear as "not
    locked" either, they are counted, not reinterpreted."""
    _seed_mixed(store)

    page = lockout_admin.list_locked_accounts(limit=50, include_unlocked=True)

    assert [a["identifier"] for a in page.accounts] == ["a@x", "z@x"]
    assert page.malformed == len(MALFORMED)


def test_each_skip_is_logged_with_the_identifier_masked(store, caplog) -> None:
    store.set(f"{LOCKOUT_PREFIX}victim@example.com", "{}")

    with caplog.at_level(logging.WARNING, logger=lockout_admin.logger.name):
        lockout_admin.iter_lockout_records(None, 10)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert mask_identifier("victim@example.com") in warnings[0]
    assert "victim@example.com" not in warnings[0]


def test_a_clean_keyspace_reports_zero_malformed(store) -> None:
    store.set(f"{LOCKOUT_PREFIX}a@x", _locked("a@x"))

    page = lockout_admin.list_locked_accounts()

    assert [a["identifier"] for a in page.accounts] == ["a@x"]
    assert page.malformed == 0


@pytest.mark.parametrize(
    ("identifier", "reason"),
    [("list@x", "a JSON list, not an object"), ("text@x", "JSONDecodeError: ")],
    ids=["not-an-object", "not-json"],
)
def test_each_skip_says_why_the_record_could_not_be_read(store, caplog, identifier, reason) -> None:
    """The warning is the operator's only clue to WHAT wrote the bad value, so it names the shape."""
    store.set(f"{LOCKOUT_PREFIX}{identifier}", MALFORMED[identifier])

    with caplog.at_level(logging.WARNING, logger=lockout_admin.logger.name):
        lockout_admin.iter_lockout_records(None, 10)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert reason in warnings[0]


class _ShortMgetRedis(_ScanRedis):
    """An MGET reply one value short of the keys it was asked for."""

    def mget(self, keys: list[str]) -> list[Any]:
        return super().mget(keys)[:-1]


def test_an_mget_reply_that_does_not_match_its_keys_is_an_error_not_a_short_page(
    monkeypatch,
) -> None:
    """Pairing keys with a short reply would drop a record and still read as a complete page."""
    short = _ShortMgetRedis()
    monkeypatch.setattr(lockout_admin, "_get_store", lambda **_kw: short)
    short.set(f"{LOCKOUT_PREFIX}a@x", _locked("a@x"))
    short.set(f"{LOCKOUT_PREFIX}z@x", _locked("z@x"))

    with pytest.raises(ValueError, match="zip"):
        lockout_admin.iter_lockout_records(None, 10)
