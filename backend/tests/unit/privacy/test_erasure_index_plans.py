"""Every statement of ``erasure_index_queries`` reads through an index (#1355).

The world is one user, one organization and one ledger entry; every public function of the
module is EXPLAINed as the request role with sequential scans forced off (``tests/app_plan.py``).
Needs Postgres: ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import app_plan
import pytest

from app.core.config import settings
from app.services.privacy import erasure_index_queries as q
from app.services.privacy import erasure_ledger_service as ledger
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = ("erasure_ledger", "user", "organization")


@pytest.fixture
def world(db_session, tmp_path, monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    user = make_user(db_session, "idxplan")
    org = make_org(db_session, "idxplan")
    entry = ledger.record_request(
        db_session, subject_type="user", subject_user_id=user.id, subject_user_uuid=user.uuid
    )
    assert entry is not None
    return {"user": user, "org": org, "entry": entry}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    return {
        "existing_user_ids": lambda: q.existing_user_ids(db, [w["user"].id]),
        "existing_organization_ids": lambda: q.existing_organization_ids(db, [w["org"].id]),
        "entries_by_id": lambda: q.entries_by_id(db, [w["entry"].id]),
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q)


@pytest.mark.parametrize("name", sorted(public_functions(q)))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)
