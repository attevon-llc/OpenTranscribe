"""The redaction reindex sweep reads the files to scan in one statement.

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

from app.services.redaction import reindex_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


@pytest.mark.parametrize("only_stale", [True, False])
@pytest.mark.parametrize("limit", [None, 50])
def test_the_reindex_selection_is_one_statement(db_session, only_stale, limit):
    assert_statements(
        db_session,
        lambda: q.completed_files_for_reindex(
            db_session, only_stale=only_stale, model_version="v1", limit=limit, unfrozen=true()
        ),
    )
