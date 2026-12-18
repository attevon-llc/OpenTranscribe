"""The legal retention sweep's DELETE is served by ``ix_legal_acceptance_retain_until``. Needs Postgres.

The statement is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``); a rolled-back savepoint keeps the ANALYZE-free plan from deleting rows.
"""

from __future__ import annotations

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.services.accounts import legal_retention_queries as q

pytestmark = pytest.mark.unit


def test_the_due_delete_uses_the_retain_until_index(db_session):
    captured = capture(db_session, lambda: q.delete_due_acceptances(db_session, 500))
    delete = [c for c in captured if "DELETE FROM legal_acceptance" in c.statement]
    assert len(delete) == 1
    assert_no_seq_scan(app_explain(db_session, delete[0], forced=True))
