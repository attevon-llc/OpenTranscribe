"""The startup quarantine statements (``takedown/quarantined_file_queries.py``) and their plans.

``quarantined_files`` and ``drifted_quarantined_files`` run under ``explain_last(..., forced=True)`` (``tests/app_plan.py``) with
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

from app.core.enums import FileStatus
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


def test_only_drifted_quarantined_files_are_read_through_the_takedown_index(
    ddl_session: Session,
):
    db = ddl_session
    for spec in TAKEDOWN_REVIEW_INDEXES:
        db.execute(text(spec.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS")))
    owner = make_user(db, "quarantine-repair-plan")
    drifted, shown, free = make_file(db, owner), make_file(db, owner), make_file(db, owner)
    drifted.is_quarantined = True
    drifted.status = FileStatus.PENDING
    shown.is_quarantined = True
    shown.status = FileStatus.QUARANTINED
    free.status = FileStatus.PENDING
    db.flush()

    assert [f.id for f in q.drifted_quarantined_files(db, after_id=0, limit=10)] == [drifted.id]
    assert q.drifted_quarantined_files(db, after_id=drifted.id, limit=10) == []
    plan = explain_last(
        db, lambda: q.drifted_quarantined_files(db, after_id=0, limit=10), forced=True
    )
    assert_no_seq_scan(plan, "media_file")


def test_quarantined_among_reads_the_named_files_by_their_uuid_index(ddl_session: Session):
    db = ddl_session
    owner = make_user(db, "quarantine-among-plan")
    held, free = make_file(db, owner), make_file(db, owner)
    held.is_quarantined = True
    db.flush()
    named = [str(held.uuid), str(free.uuid)]

    assert q.quarantined_among(db, named) == {str(held.uuid)}
    assert q.quarantined_among(db, []) == set()
    assert_no_seq_scan(
        explain_last(db, lambda: q.quarantined_among(db, named), forced=True), "media_file"
    )
