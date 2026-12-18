"""The redaction statements plan over a library-sized world without a big-table scan.

Every statement of ``redaction_queries`` is captured and explained in natural mode as the request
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

from app.services.redaction import redaction_queries as rq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment", "user_setting")
#: Name -> why a sequential scan of a big table is accepted for it.
FULL_SCANS = {
    "distinct_user_setting_values": (
        "DISTINCT over one setting key of every user, read by the admin status page; "
        "user_setting is small next to the content tables"
    ),
}

CASES: dict[str, Callable[[Any, int, int], object]] = {
    "user_setting_values": lambda db, uid, fid: rq.user_setting_values(
        db, uid, ["redaction_enabled", "redaction_pii"]
    ),
    "distinct_user_setting_values": lambda db, uid, fid: rq.distinct_user_setting_values(
        db, "redaction_enabled"
    ),
    "span_segment_rows": lambda db, uid, fid: rq.span_segment_rows(db, fid),
    "get_media_file": lambda db, uid, fid: rq.get_media_file(db, fid),
    "write_scan_result": lambda db, uid, fid: rq.write_scan_result(
        db, fid, "processing", {"redaction_status": "completed"}
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_redaction_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    fid = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": seed_handle["big_a"]}
        ).scalar_one()
    )
    statements = capture(db, lambda: CASES[name](db, seed_handle["big_a"], fid))
    assert len(statements) == 1
    if name in FULL_SCANS:
        return
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
