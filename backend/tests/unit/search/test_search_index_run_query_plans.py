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
from app_plan import assert_no_seq_scan
from app_plan import explain_last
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


@pytest.mark.parametrize("name", ["get_run", "active_run", "list_runs", "update_run"])
def test_no_sequential_scan(db_session, name):
    row = q.insert_run(db_session, **_values("building"))
    calls: dict[str, Callable[[], Any]] = {
        "get_run": lambda: q.get_run(db_session, row.uuid),
        "active_run": lambda: q.active_run(db_session),
        "list_runs": lambda: q.list_runs(db_session, before=None, limit=10),
        "update_run": lambda: q.update_run(db_session, row.uuid, total_batches=3),
    }
    plan = explain_last(db_session, calls[name], forced=True)
    assert_no_seq_scan(plan, "search_index_run")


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
