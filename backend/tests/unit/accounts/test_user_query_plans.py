"""Account lookups, the admin user listings, SCIM and the org audit screen plan over a directory.

Every statement of ``user_queries`` (sign-in and admin account lookups, the admin user lists),
``scim_queries`` (``/scim/v2/Users`` and ``/Groups``, which page by index as RFC 7644 section
3.4.2.4 requires) and ``org_audit_queries`` (the Postgres side of ``auth/audit_query``: the
organization's member set and its read-time labels) is captured and explained in natural mode
as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``, whose directory holds
20,052 accounts. Needs Postgres.

Per statement, where it applies: (a) the named index is read, (b) no sequential scan of
``user`` or another big table, (c) the scope column is in the index condition, (d) no spill and
no JIT (``app_plan``), (e) a page or point read stays far under the directory.

Counting every account (the SCIM ``totalResults`` and the admin totals with no filter) reads
every account: those are judged as one pass. A substring search (``ILIKE '%x%'``) has no B-tree
index to use; those statements are asserted bounded where a scope index exists, and the trigram
indexes that serve the instance-wide and personal-scope searches are proved in
``test_trigram_query_plans.py``.
"""

from __future__ import annotations

from typing import Any

import plan_worlds as pw
import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import assert_scope_in_index_cond
from app_plan import explain_last
from app_plan import nodes
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.auth import identity_email_queries as ieq
from app.db import lookup_indexes
from app.models.user import User
from app.services.accounts import user_queries as uq
from app.services.audit import org_audit_queries as oaq
from app.services.scim import scim_queries as sq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("user", "media_file", "speaker", "transcript_segment", "chat_message")
PAGE = 50
POINT = 10
LOWER_EMAIL_INDEX = "uq_user_lower_email"
NAME_ORDER_INDEX = "ix_user_lower_full_name_id"
SUPER_ADMIN_INDEX = "ix_user_super_admin_id"


def _plan(db, call) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


def _point(db, call) -> dict[str, Any]:
    plan = _plan(db, call)
    assert scanned(plan) < POINT, render(plan)
    return plan


def _reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def _users(db) -> int:
    return int(db.execute(text('SELECT count(*) FROM "user"')).scalar_one())


def _directory_email(i: int) -> str:
    return f"plan-lib-dir-{i:05d}@example.com"


def _whole_directory_once(plan: dict[str, Any], db) -> None:
    looped = [
        n
        for n in nodes(plan)
        if n.get("Parent Relationship") == "SubPlan" and int(n.get("Actual Loops", 1)) > 1
    ]
    assert not looped, render(plan)
    assert rows_read(plan, "user") <= _users(db), render(plan)


# --- sign-in and point lookups ---------------------------------------------------------------


def test_lookups_by_key_are_point_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = db.get(User, h["directory_a"])
    assert me is not None

    by_uuid = uq.get_user_by_uuid(db, me.uuid)
    assert by_uuid is not None and by_uuid.id == me.id
    assert uq.get_user_by_id(db, me.id) is not None
    assert ieq.find_user_by_identity_email(db, me.email) is not None
    assert ieq.find_user_by_sign_in_name(db, me.email) is not None
    assert uq.get_email_by_user_id(db, [me.id, h["big_a"]])[me.id] == me.email
    assert [u.id for u in uq.get_users_by_uuids(db, [str(me.uuid)])] == [me.id]
    assert uq.find_other_user_by_column(db, "email", me.email, h["big_a"]) is not None
    assert uq.find_other_user_by_column(db, "email", me.email, me.id) is None
    for call, column in (
        (lambda: uq.get_user_by_uuid(db, me.uuid), "uuid"),
        (lambda: uq.get_user_by_id(db, me.id), "id"),
        (lambda: uq.get_email_by_user_id(db, [me.id, h["big_a"]]), "id"),
        (lambda: uq.get_users_by_uuids(db, [str(me.uuid)]), "uuid"),
        (lambda: uq.find_other_user_by_column(db, "ldap_uid", "nobody", me.id), "ldap_uid"),
    ):
        _reads_one_of(_point(db, call), indexes_led_by(db, "user", column))
    _point(db, lambda: ieq.find_user_by_sign_in_name(db, me.email))


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
def test_case_insensitive_email_lookups_use_the_lower_email_index(seed_session, dropped):
    """Sign-in, password reset, invitations and identity edits match an address whatever its
    case (audit D9): ``lower(email) = ...`` needs an expression index, or every lookup reads the
    directory."""
    db = seed_session
    email = _directory_email(7)
    shouted = email.upper()

    assert ieq.find_user_by_identity_email(db, shouted) is not None
    assert [u.email for u in ieq.find_users_by_identity_emails(db, [email]).values()] == [email]
    assert ieq.find_other_user_by_identity_email(db, shouted, -1) is not None

    def assert_indexed() -> None:
        for call in (
            lambda: ieq.find_user_by_identity_email(db, shouted),
            lambda: ieq.find_users_by_identity_emails(db, [email, _directory_email(8)]),
            lambda: ieq.find_other_user_by_identity_email(db, shouted, -1),
            lambda: ieq.find_user_by_sign_in_name(db, shouted),
        ):
            assert_index_used(_point(db, call), LOWER_EMAIL_INDEX)

    if not dropped:
        assert_indexed()
        return
    db.execute(text(f'DROP INDEX "{LOWER_EMAIL_INDEX}"'))
    with pytest.raises(AssertionError, match="Scan"):
        assert_indexed()


def test_the_direct_sql_login_read_is_a_point_read_on_the_lower_email_index(seed_session):
    """``direct_auth``'s login row (audit D9): ``lower(email)``, exact spelling first, one row."""
    db = seed_session
    shouted = _directory_email(9).upper()

    assert db.execute(ieq.login_row_statement(shouted)).first() is not None
    plan = _point(db, lambda: db.execute(ieq.login_row_statement(shouted)).first())
    assert_index_used(plan, LOWER_EMAIL_INDEX)


def test_open_invitations_are_found_by_the_stored_address_index(seed_session):
    """Invitations store the normalised address, so the plain email index serves the lookup.

    The migrated schema names that index (``idx_user_invitation_email``, revision v377), not
    the model's ``index=True``, so the test asks the database which indexes lead with ``email``.
    """
    db = seed_session
    plan = explain_last(
        db, lambda: ieq.open_invitations_for(db, "Someone@Example.com").all(), forced=True
    )
    served_by = indexes_led_by(db, "user_invitation", "email")
    assert index_names_read(plan) & served_by, f"none of {sorted(served_by)} read\n{render(plan)}"


def test_counting_email_case_collisions_reads_the_directory_once(seed_session):
    """The runner's startup check before it builds the unique ``lower(email)`` index."""
    db = seed_session
    plan: dict[str, Any] = explain_last(
        db, lambda: lookup_indexes.email_case_collisions(db.connection()), analyze=True
    )
    _whole_directory_once(plan, db)
    assert rows_read(plan, "user") > 0, render(plan)


def test_the_first_super_admin_is_found_without_reading_the_directory(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    # ``ck_user_superuser_matches_role``: the flag moves with the role, as promotion moves it.
    db.execute(
        text("UPDATE \"user\" SET role = 'super_admin', is_superuser = true WHERE id = :u"),
        {"u": h["big_b"]},
    )

    found = uq.get_first_super_admin(db)
    assert found is not None and found.role == "super_admin"
    plan = _point(db, lambda: uq.get_first_super_admin(db))
    assert_index_used(plan, SUPER_ADMIN_INDEX)


# --- the admin user lists --------------------------------------------------------------------


def test_the_admin_list_by_name_walks_a_total_name_order(seed_session):
    """``ORDER BY lower(full_name), id``: an index in that order serves the page, and the id
    makes it total, so two accounts with one name never swap between page requests."""
    db = seed_session

    first, cursor = uq.list_users_by_name(db, None, PAGE)
    assert len(first) == PAGE and cursor is not None
    plan = _plan(db, lambda: uq.list_users_by_name(db, cursor, PAGE))
    assert_index_used(plan, NAME_ORDER_INDEX)
    assert_no_sort(plan)
    assert scanned(plan) < 10 * PAGE + 100, render(plan)


def test_the_admin_list_search_reads_a_bounded_slice_of_the_directory(seed_session):
    """``GET /admin/users?q=``: the name filter is a plain ``ILIKE`` on email and full name,
    which the trigram indexes serve; either way no page reads the whole directory twice."""
    db = seed_session

    found, _ = uq.list_users_by_name(db, None, PAGE, text_query=_directory_email(7))
    assert [u.email for u in found] == [_directory_email(7)]
    plan = _plan(db, lambda: uq.list_users_by_name(db, None, PAGE, text_query=_directory_email(7)))
    _whole_directory_once(plan, db)


def test_the_approval_queue_reads_its_status_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    db.execute(
        text("UPDATE \"user\" SET approval_status = 'pending' WHERE id = ANY(:u)"),
        {"u": [h["small_member_a"], h["small_member_b"]]},
    )

    queue, _ = uq.list_users_by_approval_status(db, "pending", None, PAGE)
    assert {u.id for u in queue} >= {h["small_member_a"], h["small_member_b"]}
    plan = _plan(db, lambda: uq.list_users_by_approval_status(db, "pending", None, PAGE))
    _reads_one_of(plan, indexes_led_by(db, "user", "approval_status"))
    assert scanned(plan) < POINT * 10, render(plan)


def test_the_admin_search_pages_in_primary_key_order(seed_session):
    """Ordered by id, a page after a cursor walks the primary key from the cursor and is the
    same on every request."""
    db = seed_session

    first, cursor = uq.search_users_paginated(
        db, text_query=None, role="user", auth_type=None, is_active=True, cursor=None, limit=PAGE
    )
    assert cursor is not None and len(first) == PAGE
    assert [u.id for u in first] == sorted(u.id for u in first)
    plan = _plan(
        db,
        lambda: uq.search_users_paginated(
            db,
            text_query=None,
            role="user",
            auth_type=None,
            is_active=True,
            cursor=cursor,
            limit=PAGE,
        ),
    )
    assert_no_sort(plan)
    _reads_one_of(plan, indexes_led_by(db, "user", "id"))
    assert scanned(plan) < 10 * PAGE + PAGE, render(plan)


def test_whole_directory_counts_read_the_directory_once(seed_session):
    db = seed_session

    row = uq.count_user_accounts(db, User.must_change_password.is_(True))
    assert row.total == _users(db) and row.active >= pw.DIRECTORY_USERS
    plan = explain_last(
        db, lambda: uq.count_user_accounts(db, User.must_change_password.is_(True)), analyze=True
    )
    _whole_directory_once(plan, db)


def test_a_directory_search_in_an_organization_starts_from_its_members(seed_session, seed_handle):
    """The share picker in organization context: candidates are the organization's members."""
    db, h = seed_session, seed_handle

    def search() -> list[User]:
        return uq.search_directory(
            db,
            text_query="dir-0001",
            caller_user_id=h["big_a"],
            org_id=h["org_a"],
            is_org_context=True,
        )

    found = search()
    assert found and all(u.email.startswith("plan-lib-dir-0001") for u in found)
    plan = explain_last(db, search, analyze=True)
    _whole_directory_once(plan, db)


# --- SCIM ------------------------------------------------------------------------------------


def test_scim_user_filters_are_point_reads_and_pages_walk_the_primary_key(seed_session):
    db = seed_session
    email = _directory_email(3)

    rows, total = sq.list_users_page(db, email=email, external_id=None, offset=0, limit=PAGE)
    assert total == 1 and rows[0].email == email
    assert sq.list_users_page(db, email=None, external_id="none", offset=0, limit=PAGE)[1] == 0
    _point(db, lambda: sq.list_users_page(db, email=email, external_id=None, offset=0, limit=1))
    _point(db, lambda: sq.list_users_page(db, email=None, external_id="x", offset=0, limit=1))
    page = _plan(
        db, lambda: sq.list_users_page(db, email=None, external_id=None, offset=0, limit=PAGE)
    )
    _reads_one_of(page, indexes_led_by(db, "user", "id"))
    assert scanned(page) < 10 * PAGE, render(page)


def test_scim_total_results_count_every_account_once(seed_session):
    """RFC 7644 ``totalResults`` with no filter: one pass over the directory."""
    from app_plan import app_explain
    from app_plan import capture

    db = seed_session
    captured = capture(
        db, lambda: sq.list_users_page(db, email=None, external_id=None, offset=0, limit=PAGE)
    )
    counts = [c for c in captured if "count(" in c.statement.lower()]
    assert len(counts) == 1
    _whole_directory_once(app_explain(db, counts[0], analyze=True), db)


def test_scim_groups_and_their_members_are_index_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    group = db.execute(
        text("SELECT uuid, name FROM user_group WHERE id = :g"), {"g": h["group_a"]}
    ).one()

    found = sq.get_group_by_uuid(db, str(group[0]))
    assert found is not None and found.id == h["group_a"]
    members = sq.get_group_members(db, h["group_a"])
    assert members and len(members) < pw.DIRECTORY_USERS // 10
    groups = sq.get_groups_of_user(db, members[0].id)
    assert h["group_a"] in {g.id for g in groups}
    rows, total = sq.list_groups_page(db, str(group[1]), 0, PAGE)
    assert total >= 1 and h["group_a"] in {g.id for g in rows}
    plan = _plan(db, lambda: sq.get_group_members(db, h["group_a"]))
    assert_scope_in_index_cond(plan, "user_group_member", "group_id")
    # The members' accounts by key: a merge join walks the primary key only up to the
    # highest member id, a nested loop probes each; either stays far under the directory.
    _reads_one_of(plan, indexes_led_by(db, "user", "id"))
    assert rows_read(plan, "user") < pw.DIRECTORY_USERS // 10, render(plan)
    _plan(db, lambda: sq.get_groups_of_user(db, members[0].id))
    _point(db, lambda: sq.get_group_by_uuid(db, str(group[0])))
    _plan(db, lambda: sq.list_groups_page(db, None, 0, PAGE))


# --- the organization audit screen -----------------------------------------------------------


def test_the_audit_scope_and_its_labels_are_read_inside_the_organization(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    member = db.get(User, h["small_member_a"])
    assert member is not None
    file_uuid = str(
        db.execute(
            text("SELECT uuid FROM media_file WHERE id = :f"), {"f": h["org_file_a"]}
        ).scalar()
    )

    assert oaq.member_id_for_uuid(db, h["org_a"], member.uuid) == member.id
    assert oaq.member_id_for_uuid(db, h["org_b"], member.uuid) is None
    scope = oaq.org_member_user_ids(db, h["org_a"])
    assert member.id in scope and h["big_b"] not in scope
    labels = oaq.member_labels(db, h["org_a"], {member.id, h["big_b"]})
    assert set(labels) == {member.id}
    assert [u for u, _ in oaq.org_file_labels(db, h["org_a"], [file_uuid])] == [file_uuid]
    assert oaq.org_file_labels(db, h["org_b"], [file_uuid]) == []

    _point(db, lambda: oaq.member_id_for_uuid(db, h["org_a"], member.uuid))
    plan = _plan(db, lambda: oaq.org_member_user_ids(db, h["org_a"]))
    assert_scope_in_index_cond(plan, "organization_membership", "organization_id")
    _point(db, lambda: oaq.member_labels(db, h["org_a"], {member.id, h["big_b"]}))
    plan = _point(db, lambda: oaq.org_file_labels(db, h["org_a"], [file_uuid]))
    _reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
