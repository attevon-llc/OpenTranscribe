"""The segment re-alignment and reindex-scope statements plan over a library-sized world.

``transcript_realign.repository`` (a segment read by public uuid, a guarded write by primary key)
and ``search_reindex_queries`` (title lookup by uuid list, the indexable-file count) are captured
and explained in natural mode as the request role (``app_plan``) over
``plan_worlds.LIBRARY_SEED``. Needs Postgres. ``count_indexable_files`` counts one owner's
completed files, so it reads that owner's rows through ``ix_media_file_user_*``, not the table.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.core.tenancy import UNSCOPED
from app.services.search import search_reindex_queries as srq
from app.services.transcripts.transcript_realign import repository as rr

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment")
TARGET = rr.Target(1, "x", 0.0, 1.0, True, "a/b.mp3", None, "en")

CASES: dict[str, Callable[[Any, int, list[str]], object]] = {
    "read_target": lambda db, uid, uuids: rr.read_target(db, str(uuid.uuid4())),
    "write_words": lambda db, uid, uuids: rr.write_words(db, TARGET, [{"word": "x"}]),
    "titles_for_uuids": lambda db, uid, uuids: srq.titles_for_uuids(
        db, uuids, organization_id=None, owner_user_id=uid, tenant_scoped=True
    ),
    "count_indexable_files": lambda db, uid, uuids: srq.count_indexable_files(
        db, user_id=uid, organization_id=UNSCOPED
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    uid = seed_handle["big_a"]
    uuids = [
        str(r[0])
        for r in db.execute(
            text("SELECT uuid FROM media_file WHERE user_id = :u ORDER BY id LIMIT 20"), {"u": uid}
        )
    ]
    statements = capture(db, lambda: CASES[name](db, uid, uuids))
    assert len(statements) == 1
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
