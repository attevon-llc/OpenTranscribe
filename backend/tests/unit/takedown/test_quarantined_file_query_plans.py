"""The startup quarantine backfill read (``takedown/quarantined_file_queries.py``) and its plan.

``quarantined_files`` runs under ``explain_last(..., forced=True)`` (``tests/app_plan.py``) with
the partial takedown review indexes built the way the runner builds them after the upgrade
(``app/db/list_indexes.py``): a plan that still scans ``media_file`` sequentially has no usable
index. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.list_indexes import TAKEDOWN_REVIEW_INDEXES
from app.services.takedown import quarantined_file_queries as q
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_only_quarantined_files_are_read_through_the_takedown_index(ddl_session: Session):
    db = ddl_session
    for spec in TAKEDOWN_REVIEW_INDEXES:
        db.execute(text(spec.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS")))
    owner = make_user(db, "quarantine-plan")
    held, free = make_file(db, owner), make_file(db, owner)
    held.is_quarantined = True
    db.flush()

    ids = {f.id for f in q.quarantined_files(db)}
    assert held.id in ids
    assert free.id not in ids
    assert_no_seq_scan(explain_last(db, lambda: q.quarantined_files(db), forced=True), "media_file")
