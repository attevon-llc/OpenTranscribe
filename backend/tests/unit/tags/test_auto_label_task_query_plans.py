"""Every statement of ``auto_label_task_queries`` is keyed; the batch reads are ONE statement.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.holds.hold_guard import unheld_file_ids
from app.services.tags import auto_label_task_queries as q
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.plan_asserts import assert_statements

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("count", [1, 30])
def test_the_batch_reads_are_one_statement_whatever_the_batch(db_session, count):
    ids = list(range(1, count + 1))
    assert_indexed(
        db_session, capture(db_session, lambda: q.file_refs_for_suggestions(db_session, ids))
    )
    assert_indexed(db_session, capture(db_session, lambda: q.suggestions_by_id(db_session, ids)))


@pytest.mark.parametrize("tenant_scoped", [True, False])
def test_pending_suggestions_are_one_statement_with_the_file_filter(db_session, tenant_scoped):
    assert_statements(
        capture(
            db_session,
            lambda: q.pending_suggestion_ids(
                db_session,
                1,
                unheld_file_ids=unheld_file_ids(),
                file_uuids=["00000000-0000-0000-0000-000000000001"] * 5,
                tenant_scoped=tenant_scoped,
                organization_id=None,
            ),
        ),
    )
