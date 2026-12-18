"""The rediarize task's reads are keyed by file and use an index.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.diarization import rediarize_queries as q
from app.services.transcripts import segment_task_queries as segments_q
from tests.fixtures.plan_asserts import assert_indexed

pytestmark = pytest.mark.unit


def test_the_reads_use_an_index(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.recorded_asr_provider(db_session, 1)))
    assert_indexed(
        db_session, capture(db_session, lambda: segments_q.file_segments_in_order(db_session, 1))
    )
