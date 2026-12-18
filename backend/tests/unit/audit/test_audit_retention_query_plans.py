"""The audit sweep issues one statement however many tables are prunable.

The pruning itself is the SQL function's (it is a ``SELECT`` over a function, which has no plan to
read); this pins the statement count and that each table is answered once. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.db.audit_protection import prunable_tables
from app.services.audit import audit_retention_queries as q

pytestmark = pytest.mark.unit


def test_every_prunable_table_is_pruned_in_one_statement(db_session):
    captured = capture(db_session, lambda: q.prune_audit_tables(db_session, 3650))

    assert len(captured) == 1 and "audit_prune" in captured[0].statement
    assert set(q.prune_audit_tables(db_session, 3650)) == {t.name for t in prunable_tables()}
