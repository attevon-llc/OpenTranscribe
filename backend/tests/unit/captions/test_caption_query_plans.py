"""The caption queries plan over a library-sized world without a big-table scan.

Every statement of ``caption_queries`` is captured and explained in natural mode as the request
role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres. Asserted per statement:
no sequential scan of a big table, no spill, no JIT, and that a batch read is ONE statement.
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

from app.services.captions import caption_queries as cq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment", "speaker")

CASES: dict[str, Callable[[Any, list[int], list[int]], object]] = {
    "speaker_label_rows": lambda db, fids, sids: cq.speaker_label_rows(db, set(sids)),
    "segments_in_time_order": lambda db, fids, sids: cq.segments_in_time_order(db, fids[0]),
    "media_file_exists": lambda db, fids, sids: cq.media_file_exists(db, fids[0]),
    "get_media_file": lambda db, fids, sids: cq.get_media_file(db, fids[0]),
    "redaction_status_by_id": lambda db, fids, sids: cq.redaction_status_by_id(db, fids),
    "redaction_state_of_file": lambda db, fids, sids: cq.redaction_state_of_file(db, fids[0]),
    "organization_id_of_file": lambda db, fids, sids: cq.organization_id_of_file(db, fids[0]),
    "available_file_ids": lambda db, fids, sids: cq.available_file_ids(
        db, fids, include_quarantined=False
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_caption_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    fids = [
        int(r[0])
        for r in db.execute(
            text("SELECT id FROM media_file WHERE user_id = :u ORDER BY id LIMIT 10"),
            {"u": seed_handle["big_a"]},
        )
    ]
    sids = [
        int(r[0])
        for r in db.execute(
            text("SELECT id FROM speaker WHERE media_file_id = ANY(:f)"), {"f": fids}
        )
    ]
    statements = capture(db, lambda: CASES[name](db, fids, sids))
    assert statements, "the call issued no statement"
    if name in {"speaker_label_rows", "redaction_status_by_id", "available_file_ids"}:
        assert len(statements) == 1
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
