"""``ledger.start_scheduled_run``: the erasure ledger's ``deferred -> pending`` transition (D-007)."""

from __future__ import annotations

import uuid

import pytest

from app.models.erasure import ErasureLedgerEntry
from app.services.privacy import ledger

pytestmark = pytest.mark.unit


def test_a_deferred_entry_becomes_pending_with_no_deferral_reason() -> None:
    entry = ErasureLedgerEntry(uuid=uuid.uuid4(), status="deferred", deferred_reason="grace_period")
    ledger.start_scheduled_run(entry)
    assert (entry.status, entry.deferred_reason) == ("pending", None)


@pytest.mark.parametrize("status", ["pending", "complete", "failed", "cancelled"])
def test_an_entry_that_is_not_deferred_is_refused_and_untouched(status: str) -> None:
    entry = ErasureLedgerEntry(uuid=uuid.uuid4(), status=status, deferred_reason="x")
    with pytest.raises(ValueError, match="not deferred"):
        ledger.start_scheduled_run(entry)
    assert (entry.status, entry.deferred_reason) == (status, "x")
