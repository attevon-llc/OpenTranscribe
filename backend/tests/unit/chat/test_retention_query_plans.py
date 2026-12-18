"""The chat retention sweep's two reads are bounded and served by an index. Needs Postgres.

Each call is captured and EXPLAINed with ``enable_seqscan = off`` (``tests/app_plan.py``): a plan
that still reads a table sequentially has no usable index.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.services.chat import retention_queries as q

pytestmark = pytest.mark.unit

_CUTOFF = datetime(2020, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "read", [q.conversations_idle_since, q.unreplied_conversations_created_before]
)
def test_the_retention_reads_use_an_index(db_session, read):
    (statement,) = capture(db_session, lambda: read(db_session, _CUTOFF, 500))
    assert_no_seq_scan(app_explain(db_session, statement, forced=True))
