"""Every statement of ``summary_task_queries`` is keyed and uses an index.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.summaries import summary_task_queries as q
from tests.fixtures.plan_asserts import assert_indexed

pytestmark = pytest.mark.unit


def test_keyed_reads_use_an_index(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.segments_with_speakers(db_session, 1)))
    assert_indexed(db_session, capture(db_session, lambda: q.get_upload_batch(db_session, 1)))
    assert_indexed(db_session, capture(db_session, lambda: q.batch_file_ids(db_session, 1)))
    assert_indexed(
        db_session, capture(db_session, lambda: q.suggestion_count(db_session, [1, 2, 3]))
    )
    assert_indexed(
        db_session, capture(db_session, lambda: q.shared_context_still_shared(db_session, 1, 2))
    )


def test_keyed_writes_use_an_index(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.set_summary_failed(db_session, 1)))
    assert_indexed(
        db_session, capture(db_session, lambda: q.set_summary_not_configured(db_session, 1))
    )
    assert_indexed(db_session, capture(db_session, lambda: q.claim_batch_grouping(db_session, 1)))
