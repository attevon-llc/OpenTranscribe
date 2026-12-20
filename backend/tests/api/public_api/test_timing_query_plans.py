"""The admin timing list reads through an index, with and without a cursor (needs Postgres).

``tests/unit/transcription/test_transcription_query_plans.py`` covers the owner-scoped read; the
administrator's list has no owner filter and pages by ``(created_at, task_id)``, so it is checked
here, for the first page and for a page after a cursor.
"""

from __future__ import annotations

from app_plan import capture

from app.db.keyset import encode_cursor
from app.services.transcription import pipeline_timing_queries as tq
from tests.unit.tags._plans import assert_indexed


def test_the_unscoped_timing_page_is_served_by_an_index(db_session):
    after = encode_cursor(["2026-01-01T00:00:00+00:00", "page-x"])
    for cursor in (None, after):
        assert_indexed(
            db_session,
            capture(db_session, lambda c=cursor: tq.list_timing_page(db_session, 50, c)),
        )
