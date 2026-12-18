"""Every statement of ``scheduled_erasure_queries`` reads through an index (#1354, #1105).

The world is one organization member with a scheduled (grace-period) erasure; every public
function of the module is EXPLAINed with sequential scans forced off (``tests/app_plan.py``).
Needs Postgres: ``scripts/test/run-backend-tests.sh --throwaway-db``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import app_plan
import pytest

from app.core.config import settings
from app.services.privacy import scheduled_erasure_queries as q
from tests.fixtures.tag_world import join
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user
from tests.unit.privacy.erasure_plan_support import assert_no_seq_scans
from tests.unit.privacy.erasure_plan_support import grace_entry
from tests.unit.privacy.erasure_plan_support import public_functions

pytestmark = pytest.mark.unit

_TABLES = ("erasure_ledger", "user", "organization", "organization_membership")


@pytest.fixture
def world(db_session, tmp_path, monkeypatch) -> dict[str, Any]:
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    user = make_user(db_session, "schedplan")
    org = make_org(db_session, "schedplan")
    join(db_session, org, user)
    entry = grace_entry(db_session, user, org)
    return {"user": user, "org": org, "entry": entry}


def _calls(db, w: dict[str, Any]) -> dict[str, Callable[[], Any]]:
    user, org, entry = w["user"], w["org"], w["entry"]
    return {
        "open_request": lambda: q.open_request(db, "org_member", user.id, org.id),
        "open_entries_for_organization": lambda: q.open_entries_for_organization(db, org.id),
        "find_organization_entry": lambda: q.find_organization_entry(db, org.id, entry.uuid),
        "user_by_uuid": lambda: q.user_by_uuid(db, str(user.uuid)),
        "is_organization_member": lambda: q.is_organization_member(db, org.id, user.id),
        "member_names": lambda: q.member_names(db, org.id, [user.id]),
        "get_organization": lambda: q.get_organization(db, org.id),
        "lock_active_super_admin_ids": lambda: q.lock_active_super_admin_ids(db),
        "user_ids_being_erased": lambda: q.user_ids_being_erased(db, [user.id]),
        "lock_entry": lambda: q.lock_entry(db, entry.id),
        "latest_self_request": lambda: q.latest_self_request(db, user.id),
        "self_request_by_uuid": lambda: q.self_request_by_uuid(db, user.id, entry.uuid),
        "other_active_super_admin_exists": lambda: q.other_active_super_admin_exists(db, user.id),
    }


def test_every_public_function_has_a_plan_case(db_session, world):
    assert set(_calls(db_session, world)) == public_functions(q)


@pytest.mark.parametrize("name", sorted(public_functions(q)))
def test_no_sequential_scan(db_session, world, name):
    assert_no_seq_scans(app_plan, db_session, _calls(db_session, world)[name], _TABLES)
