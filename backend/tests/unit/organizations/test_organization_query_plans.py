"""Plans and results of the organization, removal and tenant-stamp statements.

Each repository function of ``services/organizations`` issues its statement under
``explain_last(..., forced=True)``: a plan that still scans a named table sequentially has no
usable index (``tests/app_plan.py``). Results are checked beside the plans so a plan of the wrong
statement cannot pass.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.models.erasure import ErasureLedgerEntry
from app.services.organizations import organization_queries as oq
from app.services.organizations import removed_member_queries as rq
from app.services.organizations import tenant_stamp_backfill as backfill
from app.services.organizations import tenant_stamp_queries as sq

pytestmark = pytest.mark.unit


def test_owner_lookups_read_the_organization_by_key(gov):
    db = gov.db
    gov.org.owner_user_id = gov.admin.id
    db.flush()

    assert oq.owner_user_id(db, gov.org.id) == gov.admin.id
    assert oq.owner_user_uuid(db, gov.org.id) == gov.admin.uuid
    assert oq.owner_user_uuid(db, gov.other_org.id) is None
    assert oq.user_uuid_by_id(db, gov.alice.id) == gov.alice.uuid
    bob = oq.user_by_uuid(db, gov.bob.uuid)
    assert bob is not None and bob.id == gov.bob.id
    for call in (
        lambda: oq.owner_user_id(db, gov.org.id),
        lambda: oq.owner_user_uuid(db, gov.org.id),
        lambda: oq.user_uuid_by_id(db, gov.alice.id),
        lambda: oq.user_by_uuid(db, gov.bob.uuid),
        lambda: oq.get_organization(db, gov.org.id),
        lambda: oq.lock_organization(db, gov.org.id),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), ["organization", "user"])


def test_membership_lookups_use_the_membership_indexes(gov):
    db = gov.db

    assert oq.is_org_admin(db, gov.org.id, gov.admin.id) is True
    assert oq.is_org_admin(db, gov.org.id, gov.alice.id) is False
    assert oq.is_org_member(db, gov.alice.id) is True
    assert oq.is_org_member(db, gov.outsider.id) is False
    membership = oq.find_membership(db, gov.org.id, gov.alice.id)
    assert membership is not None and membership.role == "org:member"
    assert oq.find_membership(db, gov.org.id, gov.outsider.id) is None
    assert oq.first_active_membership_org_id(db, gov.alice.id) == gov.org.id
    assert oq.first_active_membership_org_id(db, gov.outsider.id) is None
    for call in (
        lambda: oq.is_org_admin(db, gov.org.id, gov.admin.id),
        lambda: oq.is_org_member(db, gov.alice.id),
        lambda: oq.find_membership(db, gov.org.id, gov.alice.id),
        lambda: oq.first_active_membership_org_id(db, gov.alice.id),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), "organization_membership")


def test_external_id_lookup_uses_an_index(gov):
    db = gov.db

    found = oq.find_active_org_by_external_id(db, gov.org.external_org_id)
    assert found is not None and found.id == gov.org.id
    assert oq.find_active_org_by_external_id(db, "no-such-org") is None
    plan = explain_last(
        db, lambda: oq.find_active_org_by_external_id(db, gov.org.external_org_id), forced=True
    )
    assert_no_seq_scan(plan, "organization")


def test_stored_floor_row_is_read_by_its_primary_key(gov):
    db = gov.db

    assert oq.stored_floor_row(db, gov.org.id) is None
    plan = explain_last(db, lambda: oq.stored_floor_row(db, gov.org.id), forced=True)
    assert_no_seq_scan(plan, "organization_policy")


def _removal(gov, **fields) -> ErasureLedgerEntry:
    entry = ErasureLedgerEntry(
        uuid=uuid_pkg.uuid4(),
        subject_type="user",
        subject_user_id=gov.alice.id,
        subject_user_uuid=gov.alice.uuid,
        status="deferred",
        deferred_reason="grace_period",
        actor_kind="org_admin",
        scheduled_for=datetime.now(UTC),
        sla_due_at=datetime.now(UTC),
        **fields,
    )
    gov.db.add(entry)
    gov.db.flush()
    return entry


def test_open_removals_are_listed_and_named_through_indexes(gov):
    db = gov.db
    entry = _removal(gov)
    kinds = ("super_admin", "org_admin")

    assert entry.id in {e.id for e in rq.open_removals(db, kinds)}
    found = rq.find_removal(db, entry.uuid, kinds)
    assert found is not None and found.id == entry.id
    assert rq.find_removal(db, uuid_pkg.uuid4(), kinds) is None
    assert rq.display_names(db, [gov.alice.id])[gov.alice.id]
    assert rq.display_names(db, []) == {}
    alice = rq.get_user(db, gov.alice.id)
    assert alice is not None and alice.id == gov.alice.id
    assert_no_seq_scan(
        explain_last(db, lambda: rq.find_removal(db, entry.uuid, kinds), forced=True),
        "erasure_ledger_entry",
    )
    assert_no_seq_scan(
        explain_last(db, lambda: rq.display_names(db, [gov.alice.id]), forced=True), "user"
    )
    assert_no_seq_scan(
        explain_last(db, lambda: rq.open_removals(db, kinds), forced=True), "erasure_ledger_entry"
    )


def test_tenant_stamp_statements_run_once_each_and_report(gov):
    """The backfill's SQL is the revision's; the repository runs it and reads its report."""
    db = gov.db
    conn = db.connection()
    revision = backfill._revision()

    counts = sq.run_stamp_statements(conn, revision.STAMP_STATEMENTS, "infinity")
    assert len(counts) == len(revision.STAMP_STATEMENTS)
    assert sq.run_stamp_statements(conn, [], "infinity") == []
    assert isinstance(sq.ambiguous_rows(conn, revision.AMBIGUOUS_REPORT_SQL, "infinity"), list)
    assert isinstance(sq.org_profile_uuids(conn), dict)
    # Operator tool, one pass over the legacy rows: only the plan's own refusals (JIT, spill) apply.
    explain_last(
        db, lambda: sq.run_stamp_statements(conn, revision.STAMP_STATEMENTS[-1:], "infinity")
    )
    explain_last(db, lambda: sq.ambiguous_rows(conn, revision.AMBIGUOUS_REPORT_SQL, "infinity"))
    explain_last(db, lambda: sq.org_profile_uuids(conn))
