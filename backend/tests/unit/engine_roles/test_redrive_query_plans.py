"""The engine-role re-drive statements plan over a library-sized world and batch per role.

Each statement of ``redrive_queries`` is captured and explained in natural mode as the request
role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres. Asserted: no sequential
scan of a big table, and ``waiting_rows_by_role`` reads every role in ONE statement (the
re-drive used to issue one per task type and role).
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

from app.services.engine_roles import redrive_queries as rq
from app.services.engine_roles.roles import EngineRole

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "task")
ROLES = [r.value for r in EngineRole]

CASES: dict[str, Callable[[Any, int], object]] = {
    "count_waiting": lambda db, fid: rq.count_waiting(db, ["transcription"]),
    "waiting_rows_by_role": lambda db, fid: rq.waiting_rows_by_role(
        db, ["transcription", "embed"], ROLES, 5
    ),
    "set_status_from": lambda db, fid: rq.set_status_from(
        db, "no-such-task", from_status="waiting", to_status="failed", message="x", done=True
    ),
    "media_file_of": lambda db, fid: rq.media_file_of(db, fid),
    "waiting_message_counts": lambda db, fid: rq.waiting_message_counts(db),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_redrive_statement_plans_without_a_big_table_scan(seed_session, seed_handle, name):
    db = seed_session
    fid = int(
        db.execute(
            text("SELECT min(id) FROM media_file WHERE user_id = :u"), {"u": seed_handle["big_a"]}
        ).scalar_one()
    )
    statements = capture(db, lambda: CASES[name](db, fid))
    assert statements, "the call issued no statement"
    if name == "waiting_rows_by_role":
        assert len(statements) == 1
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
