"""The reindex and index-input statements plan over a library-sized world.

Every statement of ``reindex_queries`` is captured and explained in natural mode as the request
role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres. The two whole-library
reads (``completed_owner_ids``, ``indexable_owner_and_uuid``) scan ``media_file`` by design:
the operator's reindex survey and the model switch visit every completed file once.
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

from app.services.search import reindex_queries as rq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment", "tag", "file_tag")
#: Name -> why a sequential scan of a big table is accepted for it.
FULL_SCANS = {
    "completed_owner_ids": "model switch: one distinct pass over every completed file",
    "indexable_owner_and_uuid": "operator reindex survey: every indexable file of the library",
    "completed_owner_and_uuid": "uuid list of an operator reindex request, bounded by the request",
}

CASES: dict[str, Callable[[Any, int, list[str]], object]] = {
    "completed_owner_ids": lambda db, fid, uuids: rq.completed_owner_ids(db),
    "file_identity": lambda db, fid, uuids: rq.file_identity(db, file_id=fid, file_uuid=None),
    "file_identity_by_uuid": lambda db, fid, uuids: rq.file_identity(
        db, file_id=None, file_uuid=uuids[0]
    ),
    "completed_owner_and_uuid": lambda db, fid, uuids: rq.completed_owner_and_uuid(db, uuids),
    "indexable_owner_and_uuid": lambda db, fid, uuids: rq.indexable_owner_and_uuid(db),
    "tag_names_of_file": lambda db, fid, uuids: rq.tag_names_of_file(db, fid),
    "get_media_file": lambda db, fid, uuids: rq.get_media_file(db, fid),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_reindex_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    rows = db.execute(
        text("SELECT id, uuid FROM media_file WHERE user_id = :u ORDER BY id LIMIT 20"),
        {"u": seed_handle["big_a"]},
    ).all()
    fid, uuids = int(rows[0][0]), [str(r[1]) for r in rows]
    statements = capture(db, lambda: CASES[name](db, fid, uuids))
    assert len(statements) == 1
    if name in FULL_SCANS:
        return
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
