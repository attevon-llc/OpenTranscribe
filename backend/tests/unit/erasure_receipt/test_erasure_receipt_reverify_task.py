"""The delayed erasure re-check: a tampered store is recorded and re-opened, an intact one passes."""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from app.services.erasure_receipt import measure
from app.services.erasure_receipt import read_queries
from app.services.erasure_receipt import receipt
from app.services.erasure_receipt.inventory import stores_for
from app.services.erasure_receipt.types import ErasureScope
from app.services.privacy import ledger
from app.tasks.erasure_receipt.erasure_receipt_reverify import erasure_receipt_reverify

_SCOPE = {"kind": "user", "user_id": 7}


def _deleted_store_key() -> str:
    scope = ErasureScope(kind="user", user_id=7)
    for store in stores_for(scope):
        if store.disposition not in ("retained", "ttl", "de_attributed"):
            return store.key
    raise AssertionError("the inventory has no deleted-disposition store for a user scope")


@pytest.fixture
def run(monkeypatch):
    """Run the task with a measurement of the given counts; return what it persisted and re-opened."""
    seen = SimpleNamespace(persisted=[], reopened=[])

    @contextmanager
    def fake_scope():
        yield object()

    entry = SimpleNamespace(id=1)

    def go(residual_key: str | None = None, entry_present: bool = True) -> dict[str, Any]:
        scope = ErasureScope(kind="user", user_id=7)
        counts = {s.key: 0 for s in stores_for(scope)}
        if residual_key:
            counts[residual_key] = 3
        monkeypatch.setattr("app.db.session_utils.session_scope", fake_scope)
        monkeypatch.setattr(measure, "measure_all", lambda *_a, **_k: counts)
        monkeypatch.setattr(
            read_queries, "get_ledger_entry", lambda _db, _u: entry if entry_present else None
        )
        monkeypatch.setattr(
            receipt,
            "persist_receipt",
            lambda _db, e, data, phase: seen.persisted.append((e, data.outcome, phase)),
        )
        monkeypatch.setattr(ledger, "reopen_entry", lambda _db, e: seen.reopened.append(e))
        result: dict[str, Any] = erasure_receipt_reverify.run(str(uuid4()), _SCOPE, {})
        return result

    return SimpleNamespace(go=go, seen=seen)


def test_a_store_that_was_put_back_is_recorded_and_reopens_the_entry(run):
    result = run.go(residual_key=_deleted_store_key())

    assert result == {"status": "residual", "residual_total": 3}
    assert [(o, p) for _e, o, p in run.seen.persisted] == [("residual", "delayed")]
    assert len(run.seen.reopened) == 1


def test_an_intact_erasure_passes_without_reopening(run):
    result = run.go()

    assert result == {"status": "verified", "residual_total": 0}
    assert [(o, p) for _e, o, p in run.seen.persisted] == [("verified", "delayed")]
    assert run.seen.reopened == []


def test_a_missing_ledger_entry_stores_nothing(run):
    result = run.go(residual_key=_deleted_store_key(), entry_present=False)

    assert result == {"status": "no_entry"}
    assert run.seen.persisted == []
    assert run.seen.reopened == []
