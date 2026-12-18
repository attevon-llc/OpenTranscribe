"""Every statement of ``erasure_notification_queries`` reads through an index (#1105, #1104).

Each public function is called on a seeded world and every statement it issued is EXPLAINed as the
request role with ``enable_seqscan = off`` (``tests/app_plan.py``). Needs Postgres: run with
``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import app_plan
import pytest

from app.core.config import settings
from app.services.privacy import erasure_notification_queries as q
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = ("erasure_ledger", "user", "organization_membership")


@pytest.fixture
def world(db_session, tmp_path, monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    admin = make_user(db_session, "ntfplan")
    org = make_org(db_session, "ntfplan")
    join(db_session, org, admin, "org:admin")
    return {"admin": admin, "org": org}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    admin, org = w["admin"], w["org"]
    now = datetime.now(UTC)
    return {
        "organization_admin_ids": lambda: q.organization_admin_ids(db, org.id),
        "admin_ids_of_member_organizations": lambda: q.admin_ids_of_member_organizations(
            db, admin.id
        ),
        "active_recipients": lambda: q.active_recipients(db, [admin.id]),
        "reminder_candidates": lambda: q.reminder_candidates(
            db, ("org_member", "organization"), now, now + timedelta(hours=24)
        ),
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q)


@pytest.mark.parametrize("name", sorted(public_functions(q)))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)
