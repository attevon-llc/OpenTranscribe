"""The redaction reindex sweep reads the files to scan in one statement.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import true

from app.services.redaction import reindex_queries as q
from tests.fixtures.plan_asserts import assert_statements

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("only_stale", [True, False])
@pytest.mark.parametrize("limit", [None, 50])
def test_the_reindex_selection_is_one_statement(db_session, only_stale, limit):
    assert_statements(
        capture(
            db_session,
            lambda: q.completed_files_for_reindex(
                db_session, only_stale=only_stale, model_version="v1", limit=limit, unfrozen=true()
            ),
        ),
    )
