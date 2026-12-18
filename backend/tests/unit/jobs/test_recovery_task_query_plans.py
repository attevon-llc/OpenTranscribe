"""The recovery sweep reads its stale task rows in one statement, however many there are.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.services.jobs import recovery_task_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


@pytest.mark.parametrize("count", [1, 40])
def test_the_stale_tasks_are_one_statement_whatever_the_count(db_session, count):
    ids = [f"task-{n}" for n in range(count)]
    assert_indexed(db_session, lambda: q.tasks_by_ids(db_session, ids))
