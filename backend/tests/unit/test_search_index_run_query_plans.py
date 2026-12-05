"""Every ``search_index_run`` query uses its named index (#1232 Lane A). Needs Postgres.

The pattern of ``test_service_token_query_plans.py``: each repository call is captured as it
runs, then EXPLAINed with ``enable_seqscan = off``; a plan that still reads the table
sequentially has no usable index for that query. Also a round trip of the record and the
one-active rule, against the real table. Runs in the wave, not in a lane.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.services.search import rebuild_run_queries as q

pytestmark = pytest.mark.unit


def _values(state: str) -> dict[str, Any]:
    return {
        "uuid": uuid_pkg.uuid4(),
        "state": state,
        "source_index": "transcript_chunks_v6_0001",
        "target_index": "transcript_chunks_v6_0002",
        "model_name": "m",
        "previous_model_name": "p",
        "spec": {"model": "m", "dimension": 384},
    }


def _plan_of(db: Any, call: Callable[[], Any]) -> str:
    captured: list[Any] = []
    real_execute = db.execute

    def spy(stmt, *a, **k):
        captured.append(stmt)
        return real_execute(stmt, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    assert captured, "the repository function issued no statement"
    db.execute(text("SET LOCAL enable_seqscan = off"))
    sql = str(captured[-1].compile(db.get_bind(), compile_kwargs={"literal_binds": True}))
    return "\n".join(r[0] for r in db.execute(text("EXPLAIN " + sql)))


@pytest.mark.parametrize("name", ["get_run", "active_run", "list_runs", "update_run"])
def test_no_sequential_scan(db_session, name):
    row = q.insert_run(db_session, **_values("building"))
    calls: dict[str, Callable[[], Any]] = {
        "get_run": lambda: q.get_run(db_session, row.uuid),
        "active_run": lambda: q.active_run(db_session),
        "list_runs": lambda: q.list_runs(db_session, before=None, limit=10),
        "update_run": lambda: q.update_run(db_session, row.uuid, total_batches=3),
    }
    plan = _plan_of(db_session, calls[name])
    assert "Seq Scan on search_index_run" not in plan, plan


def test_the_record_round_trips_and_only_one_run_is_active(db_session):
    first = q.insert_run(db_session, **_values("building"))
    assert q.active_run(db_session) is first
    with pytest.raises(IntegrityError, match="uq_search_index_run_one_active"):
        with db_session.begin_nested():
            q.insert_run(db_session, **_values("swapped"))
    assert q.update_run(db_session, first.uuid, state="retired") == 1
    db_session.expire_all()
    assert q.active_run(db_session) is None
    reread = q.get_run(db_session, first.uuid)
    assert reread is not None
    assert reread.state == "retired"
    with pytest.raises(ValueError, match="Not mutable"):
        q.update_run(db_session, first.uuid, source_index="x")
