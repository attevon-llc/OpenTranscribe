"""``tests/app_plan.py`` against Postgres: what capture sees and what ``app_explain`` can run.

Needs the migrated database (``db_session``): wave suite. The no-database half is
``test_app_plan_helpers.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import capture
from app_plan import explain_last
from app_plan import nodes
from app_plan import render
from sqlalchemy import select
from sqlalchemy import text

from app.models.media import MediaFile

pytestmark = pytest.mark.unit


def _execute_spy(db, call: Callable[[], object]) -> list[object]:
    """The capture the old plan helper used: a spy on ``Session.execute``."""
    seen: list[object] = []
    real = db.execute

    def spy(stmt, *a, **k):
        seen.append(stmt)
        return real(stmt, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    return seen


def test_capture_sees_a_scalars_read_the_execute_spy_missed(db_session):
    def read():
        return db_session.scalars(select(MediaFile.id).where(MediaFile.id == -1)).all()

    assert _execute_spy(db_session, read) == []
    captured = capture(db_session, read)

    assert len(captured) == 1
    assert "FROM media_file" in captured[0].statement
    plan = app_explain(db_session, captured[0], forced=True)
    # The captured statement is the point read the spy missed: the key is an index condition.
    # Which index serves ``id = -1`` (the primary key, or a covering one that leads with ``id``)
    # is the planner's choice and moves as indexes are added; the meaning does not.
    assert_scope_in_index_cond(plan, "media_file", "id")
    assert_no_seq_scan(plan, "media_file")


def test_a_uuid_array_parameter_is_explained_as_the_driver_sent_it(db_session):
    """The old helper re-rendered the statement with ``literal_binds``: a value passed to
    ``execute`` separately is not part of the statement, so ``uuid[]`` rendered as NULL and the
    plan was of a different query. The captured parameters are the ones the driver received."""
    stmt = text("SELECT id FROM media_file WHERE uuid = ANY(CAST(:uuids AS uuid[]))")
    params = {"uuids": [str(uuid.uuid4()), str(uuid.uuid4())]}
    rendered = str(stmt.compile(db_session.get_bind(), compile_kwargs={"literal_binds": True}))
    assert "CAST(NULL AS uuid[])" in rendered

    plan = explain_last(db_session, lambda: db_session.execute(stmt, params).all(), forced=True)

    # The plan is of the query the driver ran: both uuids sit in the index condition. Which of
    # the two indexes on media_file.uuid (media_file_uuid_key, idx_media_file_uuid) serves it
    # is the planner's coin toss between equal costs, so it is not asserted.
    assert_scope_in_index_cond(plan, "media_file", "uuid")
    conds = " ".join(n.get("Index Cond", "") for n in nodes(plan))
    assert all(u in conds for u in params["uuids"]), render(plan)
    assert_no_seq_scan(plan, "media_file")


def test_analyze_of_a_write_leaves_nothing_behind(db_session):
    marker = f"app-plan-{uuid.uuid4().hex}"
    insert = text("INSERT INTO system_settings (key, value) VALUES (:k, 'x')")
    (stmt,) = capture(db_session, lambda: db_session.execute(insert, {"k": marker}))
    db_session.execute(text("DELETE FROM system_settings WHERE key = :k"), {"k": marker})

    plan = app_explain(db_session, stmt, analyze=True, buffers=True, forced=True)

    assert plan["Node Type"] == "ModifyTable"
    assert plan["Actual Loops"] == 1
    left = db_session.execute(
        text("SELECT count(*) FROM system_settings WHERE key = :k"), {"k": marker}
    ).scalar_one()
    assert left == 0
    assert db_session.execute(text("SHOW enable_seqscan")).scalar_one() == "on"
