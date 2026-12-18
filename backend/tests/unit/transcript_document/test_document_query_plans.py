"""The transcript-document file read plans over a library-sized world without a table scan.

``document_queries.available_media_file`` is captured and explained in natural mode as the
request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``, for both reader kinds. Needs
Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.services.transcript_document import document_queries as dq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED


@pytest.mark.parametrize("include_quarantined", [False, True])
def test_available_media_file_reads_one_row_by_key(seed_session, seed_handle, include_quarantined):
    db = seed_session
    fid = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": seed_handle["big_a"]}
        ).scalar_one()
    )
    statements = capture(
        db, lambda: dq.available_media_file(db, fid, include_quarantined=include_quarantined)
    )
    assert len(statements) == 1
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), ("media_file",))
