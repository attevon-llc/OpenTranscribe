"""The erasure ledger's read queries (``privacy/ledger_queries.py``) and the index each one uses.

Each call is captured, then EXPLAINed with ``enable_seqscan = off``: a plan that still reads
``erasure_ledger`` sequentially has no usable index. The sweep, the grace executor, the SLA
measurement and the sharing resolvers read the ledger on every tick or request, and on a healthy
deployment nearly every row is ``complete``, so these must stay on their partial indexes.
``completed_entries`` and ``index_check_entries`` read the ``complete`` rows through the two
partial indexes v523 adds. Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from app_plan import index_scans
from app_plan import render

from app.services.privacy import ledger_queries

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 18, tzinfo=UTC)

#: The two partial indexes on an open self-service request's predicate
#: (``deferred`` / ``grace_period``); the planner may read either for those reads.
_OPEN_GRACE = ("ix_erasure_ledger_due_grace", "uq_erasure_ledger_open_grace_subject")

#: Each read, and the indexes that serve it (``models/erasure.py`` ``__table_args__``).
_INDEXED: dict[str, tuple[Callable[[Any], object], tuple[str, ...]]] = {
    "open_entries": (
        lambda db: ledger_queries.open_entries(db, limit=5),
        ("ix_erasure_ledger_open",),
    ),
    "overdue_entries": (
        lambda db: ledger_queries.overdue_entries(db, now=_NOW),
        ("ix_erasure_ledger_open",),
    ),
    "due_grace_entries": (
        lambda db: ledger_queries.due_grace_entries(db, limit=5, now=_NOW),
        _OPEN_GRACE,
    ),
    "completed_entries": (
        lambda db: ledger_queries.completed_entries(db, limit=5),
        ("ix_erasure_ledger_completed",),
    ),
    "index_check_entries": (
        lambda db: ledger_queries.index_check_entries(db, limit=5),
        ("ix_erasure_ledger_index_check",),
    ),
    "owners_pending_removal": (
        lambda db: db.execute(ledger_queries.owners_pending_removal()).all(),
        _OPEN_GRACE,
    ),
}


@pytest.mark.parametrize("name", sorted(_INDEXED))
def test_ledger_read_uses_its_partial_index(db_session, name):
    call, indexes = _INDEXED[name]
    plan = explain_last(db_session, lambda: call(db_session), forced=True)
    assert_no_seq_scan(plan, "erasure_ledger")
    used = {index for index, table in index_scans(plan) if table == "erasure_ledger"}
    assert used & set(indexes), render(plan)
