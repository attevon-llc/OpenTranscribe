"""Audit events leave the server with uuids, never the integer keys they were stored with (BE-10a).

``with_public_ids`` replaces ``user_id`` / ``target_user_id`` / ``organization_id`` with the rows'
uuids in two set-based reads, and both reads use the primary key. Needs Postgres (pending the
wave run).
"""

from __future__ import annotations

import pytest
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last

from app.services.audit import audit_id_queries as q
from app.services.audit.audit_public_ids import with_public_ids
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_integer_keys_become_uuids_and_a_gone_row_becomes_none(db_session):
    actor = make_user(db_session, "audit-actor")
    target = make_user(db_session, "audit-target")
    org = make_org(db_session, "audit-org")
    logs = [
        {"id": "a", "user_id": actor.id, "target_user_id": target.id, "organization_id": org.id},
        {"id": "b", "user_id": 2_000_000_000, "target_user_id": None, "event_type": "x"},
    ]

    mapped = with_public_ids(db_session, logs)

    assert mapped[0] == {
        "id": "a",
        "user_uuid": str(actor.uuid),
        "target_user_uuid": str(target.uuid),
        "organization_uuid": str(org.uuid),
    }
    assert mapped[1] == {
        "id": "b",
        "event_type": "x",
        "user_uuid": None,
        "target_user_uuid": None,
        "organization_uuid": None,
    }


def test_a_page_without_organizations_costs_one_statement(db_session):
    users = [make_user(db_session, f"audit-many-{n}") for n in range(5)]
    logs = [{"user_id": u.id, "target_user_id": users[0].id} for u in users]

    statements = capture(db_session, lambda: with_public_ids(db_session, logs))

    assert len(statements) == 1  # no organization ids: only the user read runs


@pytest.mark.parametrize("which", ["users", "organizations"])
def test_each_read_uses_the_primary_key(db_session, which):
    user = make_user(db_session, "audit-plan")
    org = make_org(db_session, "audit-plan")
    call = {
        "users": lambda: q.user_uuids_for_ids(db_session, [user.id]),
        "organizations": lambda: q.organization_uuids_for_ids(db_session, [org.id]),
    }[which]
    plan = explain_last(db_session, call, forced=True)
    assert_no_seq_scan(plan, ('"user"', "organization"))
