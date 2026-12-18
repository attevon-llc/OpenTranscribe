"""The storage recovery backfills read their candidates in one statement each.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import true

from app.services.storage import recovery_queries as q
from tests.fixtures.plan_asserts import assert_statements

pytestmark = pytest.mark.unit


def test_the_backfill_scans_are_one_statement_each(db_session):
    assert_statements(
        capture(db_session, lambda: q.user_files_with_duration(db_session, 1, true()))
    )
    assert_statements(
        capture(db_session, lambda: q.duration_overwrite_rows(db_session, 1, 2.0, true()))
    )
    assert_statements(
        capture(db_session, lambda: q.duration_overwrite_rows(db_session, None, 2.0, true()))
    )
