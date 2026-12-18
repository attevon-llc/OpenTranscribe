"""Plans and results of the access statements: tenant probes, uuid lookups, grants, group files.

Each repository function of ``services/access`` runs under ``explain_last(..., forced=True)``: a
plan that still scans a named table sequentially has no usable index (``tests/app_plan.py``).
Results are asserted beside the plans so a plan of the wrong statement cannot pass.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import explain_last

from app.models.group import UserGroup
from app.models.group import UserGroupMember
from app.models.sharing import CollectionShare
from app.models.support_access import SupportAccessGrant
from app.models.user import User
from app.services.access import group_file_index_service as files_svc
from app.services.access import group_queries as gq
from app.services.access import support_grant_queries as sg
from app.services.access import tenant_queries as tq
from app.services.access import tenant_sharing
from app.services.access import uuid_queries as uq
from app.services.access.platform_bypass import _active_orgs_exist
from app.services.access.support_access_service import _target_is_usable

pytestmark = pytest.mark.unit


def _group(gov, *members) -> UserGroup:
    group = UserGroup(name=f"g-{uuid_pkg.uuid4().hex[:8]}", owner_id=gov.admin.id)
    gov.db.add(group)
    gov.db.flush()
    gov.db.add_all(UserGroupMember(group_id=group.id, user_id=m.id) for m in members)
    gov.db.flush()
    return group


def _share_to_group(gov, collection, group) -> None:
    gov.db.add(
        CollectionShare(
            collection_id=collection.id,
            shared_by_id=gov.alice.id,
            target_type="group",
            target_group_id=group.id,
            permission="viewer",
        )
    )
    gov.db.flush()


def test_active_org_probe_and_predicate_evaluation(gov):
    db = gov.db

    assert tq.active_orgs_exist(db) is True
    assert _active_orgs_exist(db) is True
    assert tq.evaluate(db, tenant_sharing.owner_in_tenant(gov.alice.id, gov.org.id)) is True
    assert tq.evaluate(db, tenant_sharing.owner_in_tenant(gov.outsider.id, gov.org.id)) is False
    assert tenant_sharing.user_in_tenant(db, gov.outsider.id, None) is True
    # One row per tenant, so a sequential scan is the right plan; the plan helper still refuses JIT and spills.
    explain_last(db, lambda: tq.active_orgs_exist(db))
    plan = explain_last(
        db,
        lambda: tq.evaluate(db, tenant_sharing.owner_in_tenant(gov.alice.id, gov.org.id)),
        forced=True,
    )
    assert_no_seq_scan(plan, "organization_membership")


def test_group_member_counts_by_tenant(gov):
    db = gov.db
    group = _group(gov, gov.alice, gov.outsider)

    assert tq.group_members_outside_org(db, group.id, gov.org.id) == 1
    assert tq.group_members_in_any_org(db, group.id) == 1
    assert tenant_sharing.group_members_outside_org is tq.group_members_outside_org
    for call in (
        lambda: tq.group_members_outside_org(db, group.id, gov.org.id),
        lambda: tq.group_members_in_any_org(db, group.id),
    ):
        assert_no_seq_scan(
            explain_last(db, call, forced=True), ["user_group_member", "organization_membership"]
        )


def test_uuid_lookup_is_one_indexed_statement(gov):
    db = gov.db

    found = uq.find_by_uuid(db, User, gov.alice.uuid)
    assert found is not None and found.id == gov.alice.id
    assert uq.find_by_uuid(db, User, uuid_pkg.uuid4()) is None
    assert len(capture(db, lambda: uq.find_by_uuid(db, User, gov.alice.uuid))) == 1
    assert_no_seq_scan(
        explain_last(db, lambda: uq.find_by_uuid(db, User, gov.alice.uuid), forced=True), "user"
    )


def _grant(gov, **fields) -> SupportAccessGrant:
    grant = SupportAccessGrant(
        uuid=uuid_pkg.uuid4(),
        target_kind="organization",
        organization_id=gov.org.id,
        grantee_user_id=gov.outsider.id,
        access_level="read",
        grant_mode="approved",
        reason="plan test of the grant statements, long enough for the check",
        requested_duration_minutes=30,
        requested_at=datetime.now(UTC),
        **fields,
    )
    gov.db.add(grant)
    gov.db.flush()
    return grant


def test_grant_lookups_and_target_checks(gov):
    db = gov.db
    grant = _grant(gov)
    gov.org.is_active = True

    org = sg.active_organization_by_uuid(db, gov.org.uuid)
    assert org is not None and org.id == gov.org.id
    assert sg.active_organization_by_uuid(db, uuid_pkg.uuid4()) is None
    user = sg.user_by_uuid(db, gov.alice.uuid)
    assert user is not None and user.id == gov.alice.id
    found = sg.grant_by_uuid(db, grant.uuid)
    assert found is not None and found.id == grant.id
    assert sg.active_org_admin_ids(db, gov.org.id) == [gov.admin.id]
    assert sg.organization_is_active(db, gov.org.id) is True
    assert sg.user_is_active(db, gov.alice.id) is True
    assert sg.user_is_active(db, -1) is False
    assert _target_is_usable(db, grant) is True
    for call, tables in (
        (lambda: sg.active_organization_by_uuid(db, gov.org.uuid), "organization"),
        (lambda: sg.user_by_uuid(db, gov.alice.uuid), "user"),
        (lambda: sg.grant_by_uuid(db, grant.uuid), "support_access_grant"),
        (lambda: sg.active_org_admin_ids(db, gov.org.id), "organization_membership"),
        (lambda: (db.expire_all(), sg.organization_is_active(db, gov.org.id)), "organization"),
        (lambda: (db.expire_all(), sg.user_is_active(db, gov.alice.id)), "user"),
    ):
        assert_no_seq_scan(explain_last(db, call, forced=True), tables)


def test_a_decision_is_won_once_and_a_revoke_is_won_once(gov):
    db = gov.db
    grant = _grant(gov)
    cutoff = datetime.now(UTC) - timedelta(hours=72)
    values = {
        "decision": "approved",
        "decided_at": datetime.now(UTC),
        "decided_by_user_id": gov.admin.id,
    }

    assert sg.decide_grant(db, grant.id, values, cutoff) is True
    assert sg.decide_grant(db, grant.id, values, cutoff) is False
    assert (
        sg.revoke_grant(db, grant.id, revoked_at=datetime.now(UTC), revoked_by=gov.admin.id) is True
    )
    assert (
        sg.revoke_grant(db, grant.id, revoked_at=datetime.now(UTC), revoked_by=gov.admin.id)
        is False
    )
    fresh = _grant(gov)
    assert_no_seq_scan(
        explain_last(db, lambda: sg.decide_grant(db, fresh.id, values, cutoff), forced=True),
        "support_access_grant",
    )
    assert_no_seq_scan(
        explain_last(
            db,
            lambda: sg.revoke_grant(
                db, fresh.id, revoked_at=datetime.now(UTC), revoked_by=gov.admin.id
            ),
            forced=True,
        ),
        "support_access_grant",
    )


def test_group_shared_files_are_one_joined_statement(gov):
    """No share -> none; a shared collection -> its files, each once; another group's -> excluded."""
    db = gov.db
    group = _group(gov, gov.alice)
    other = _group(gov, gov.bob)
    first, second = gov.file(gov.alice), gov.file(gov.alice)
    one, two = gov.collection(gov.alice), gov.collection(gov.alice)
    gov.put(one, first)
    gov.put(two, first, second)

    assert gq.shared_file_ids(db, group.id) == []
    _share_to_group(gov, one, group)
    assert gq.shared_file_ids(db, group.id) == [first.id]
    _share_to_group(gov, two, group)
    assert gq.shared_file_ids(db, group.id) == sorted([first.id, second.id])
    assert gq.shared_file_ids(db, other.id) == []
    assert files_svc.get_group_shared_file_ids(db, group.id) == sorted([first.id, second.id])
    assert len(capture(db, lambda: gq.shared_file_ids(db, group.id))) == 1
    plan = explain_last(db, lambda: gq.shared_file_ids(db, group.id), forced=True)
    assert_no_seq_scan(plan, ["collection_share", "collection_member"])
