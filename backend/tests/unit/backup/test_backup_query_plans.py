"""The backup alert recipient read is one statement (``backup_queries``).

Captured with its parameters and EXPLAINed with ``enable_seqscan = off`` (``tests/app_plan.py``).
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.backup import backup_queries as q
from tests.fixtures.plan_asserts import assert_statements

pytestmark = pytest.mark.unit


def test_admin_recipients_are_one_statement(db_session):
    assert_statements(capture(db_session, lambda: q.admin_user_ids(db_session)))
