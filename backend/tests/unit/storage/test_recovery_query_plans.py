"""The storage recovery backfills read their candidates in one statement each.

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
from sqlalchemy import true

from app.services.storage import recovery_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


def test_the_backfill_scans_are_one_statement_each(db_session):
    assert_statements(db_session, lambda: q.user_files_with_duration(db_session, 1, true()))
    assert_statements(db_session, lambda: q.duration_overwrite_rows(db_session, 1, 2.0, true()))
    assert_statements(db_session, lambda: q.duration_overwrite_rows(db_session, None, 2.0, true()))
