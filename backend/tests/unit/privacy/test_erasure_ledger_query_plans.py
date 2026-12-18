"""The erasure ledger's read queries (``privacy/ledger_queries.py``) and the index each one uses.

Each call is captured, then EXPLAINed with ``enable_seqscan = off``: a plan that still reads
``erasure_ledger`` sequentially has no usable index. The sweep, the grace executor, the SLA
measurement and the sharing resolvers read the ledger on every tick or request, and on a healthy
deployment nearly every row is ``complete``, so these must stay on their partial indexes.
``completed_entries`` and ``index_check_entries`` read the ``complete`` rows, which no index
serves (forced, the plan is still a sequential scan): they are not covered here. Needs Postgres:
run with ``scripts/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.services.privacy import ledger_queries

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 18, tzinfo=UTC)

#: Each read, and the index that serves it (``models/erasure.py`` ``__table_args__``).
_INDEXED: dict[str, tuple[Callable[[Any], object], str]] = {
    "open_entries": (
        lambda db: ledger_queries.open_entries(db, limit=5),
        "ix_erasure_ledger_open",
    ),
    "overdue_entries": (
        lambda db: ledger_queries.overdue_entries(db, now=_NOW),
        "ix_erasure_ledger_open",
    ),
    "due_grace_entries": (
        lambda db: ledger_queries.due_grace_entries(db, limit=5, now=_NOW),
        "ix_erasure_ledger_due_grace",
    ),
    "owners_pending_removal": (
        lambda db: db.execute(ledger_queries.owners_pending_removal()).all(),
        "uq_erasure_ledger_open_grace_subject",
    ),
}


@pytest.mark.parametrize("name", sorted(_INDEXED))
def test_ledger_read_uses_its_partial_index(db_session, name):
    call, index = _INDEXED[name]
    plan = explain_last(db_session, lambda: call(db_session), forced=True)
    assert_no_seq_scan(plan, "erasure_ledger")
    assert_index_used(plan, index)
