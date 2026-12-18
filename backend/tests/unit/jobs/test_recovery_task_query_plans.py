"""The recovery sweep reads its stale task rows in one statement, however many there are.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.jobs import recovery_task_queries as q
from tests.fixtures.plan_asserts import assert_indexed

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("count", [1, 40])
def test_the_stale_tasks_are_one_statement_whatever_the_count(db_session, count):
    ids = [f"task-{n}" for n in range(count)]
    assert_indexed(db_session, capture(db_session, lambda: q.tasks_by_ids(db_session, ids)))
