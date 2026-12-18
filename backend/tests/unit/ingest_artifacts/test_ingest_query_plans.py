"""The ingest-artifact statements plan over a library-sized world without a big-table scan.

Every statement of ``ingest_queries`` is captured and explained in natural mode as the request
role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.services.ingest_artifacts import ingest_queries as iq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment", "speaker", "file_facts")

CASES: dict[str, Callable[[Any, int], object]] = {
    "opening_segment_texts": lambda db, fid: iq.opening_segment_texts(db, fid, 12),
    "get_media_file": lambda db, fid: iq.get_media_file(db, fid),
    "segments_with_speaker": lambda db, fid: iq.segments_with_speaker(db, fid),
    "speakers_of_file": lambda db, fid: iq.speakers_of_file(db, fid),
    "facts_of_file": lambda db, fid: iq.facts_of_file(db, fid),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_ingest_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    fid = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": seed_handle["big_a"]}
        ).scalar_one()
    )
    statements = capture(db, lambda: CASES[name](db, fid))
    assert statements, "the call issued no statement"
    assert len(statements) == 1
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
