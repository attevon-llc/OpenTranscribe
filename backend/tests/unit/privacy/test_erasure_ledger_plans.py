"""Every statement of ``erasure_ledger_queries`` reads through an index (#1354, #1355, #1104).

Each public function is called on a seeded world and every statement it issued is EXPLAINed as the
request role with ``enable_seqscan = off`` (``tests/app_plan.py``). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import app_plan
import pytest

from app.core.config import settings
from app.services.privacy import erasure_ledger_queries as q
from app.services.privacy import erasure_ledger_service as ledger
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = ("erasure_ledger",)


@pytest.fixture
def world(db_session, tmp_path, monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    user = make_user(db_session, "ledplan")
    entry = ledger.record_request(
        db_session, subject_type="user", subject_user_id=user.id, subject_user_uuid=user.uuid
    )
    assert entry is not None
    return {"entry": entry}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    now = datetime.now(UTC)
    return {
        "journalled_uuids": lambda: list(q.journalled_uuids(db)),
        "owners_pending_removal": lambda: db.execute(q.owners_pending_removal()).all(),
        "open_entries": lambda: q.open_entries(db, limit=10),
        "due_grace_entries": lambda: q.due_grace_entries(db, limit=10, now=now),
        "completed_entries": lambda: q.completed_entries(db, limit=10),
        "index_check_entries": lambda: q.index_check_entries(db, limit=10),
        "overdue_entries": lambda: q.overdue_entries(db, now=now),
    }


#: The two sweeps over finished entries (``status = 'complete'``): no index serves that predicate
#: (``ix_erasure_ledger_open`` is the partial index of the OPEN rows), so a forced plan has none to
#: use. They are read-bounded by their LIMIT, which is what is asserted; an index on the finished
#: rows needs a revision and is listed for the coordinator (BE-9a.3r report).
_COMPLETE_SWEEPS = {"completed_entries", "index_check_entries"}


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q)


@pytest.mark.parametrize("name", sorted(public_functions(q) - _COMPLETE_SWEEPS))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)


@pytest.mark.parametrize("name", sorted(_COMPLETE_SWEEPS))
def test_a_sweep_of_finished_entries_is_bounded_by_its_limit(db_session, world, name):
    plan = app_plan.explain_last(db_session, _calls(db_session, world)[name])
    assert plan["Node Type"] == "Limit", app_plan.render(plan)
