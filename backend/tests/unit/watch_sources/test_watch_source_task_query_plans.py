"""Every statement of ``watch_source_task_queries`` is keyed, and a batch of paths is ONE statement.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.watch_sources import watch_source_task_queries as q
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.plan_asserts import assert_statements

pytestmark = pytest.mark.unit


def test_keyed_reads_use_an_index(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.source_by_id(db_session, 1)))
    assert_indexed(
        db_session,
        capture(db_session, lambda: q.terminal_paths(db_session, 1, ["imported", "failed"])),
    )


@pytest.mark.parametrize("count", [1, 50])
def test_the_tracking_rows_of_a_scan_are_one_statement(db_session, count):
    paths = [f"/watch/{n}.mp4" for n in range(count)]
    assert_indexed(
        db_session, capture(db_session, lambda: q.tracked_files_by_path(db_session, 1, paths))
    )


def test_the_enabled_sources_are_one_statement(db_session):
    assert_statements(capture(db_session, lambda: q.enabled_sources(db_session)))
