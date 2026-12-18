"""The per-request permission reads plan the way a request needs them, on a library-sized world.

Every statement of ``app/services/access/permission_queries.py`` (the SQL of ``permission_service`` and
``collection_visibility``, which run on most requests) is captured and explained in natural
mode as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``: 52 owners, 50,000
files, 500,000 speakers, two organizations and a provisioned directory, statistics included.
Needs Postgres.

Per statement, where it applies: (a) the index that should serve it is read, (b) no sequential
scan of a big table (``media_file``, ``transcript_segment``, ``speaker``, ``chat_message``,
``user``), (c) the tenant column is in the index condition of the tenant table it scopes, (d)
no spill and no JIT (``app_plan`` refuses both), (e) a page or point read touches far fewer rows
than the table holds. ``collection`` and ``collection_share`` hold a few hundred rows here, as in
a real library, so a sequential scan of them is the planner's right answer and is not refused.
Index names come from the migrated schema (``plan_worlds.indexes_led_by``), not the models.
"""

from __future__ import annotations

from typing import Any

import plan_worlds as pw
import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import explain_last
from app_plan import render
from app_plan import scanned
from library_plan import assert_pick_scoped
from library_plan import plan_of
from library_plan import plans_of
from library_plan import reads_one_of
from library_plan import scanned_beyond
from library_plan import sql_ids
from plan_worlds import LIBRARY_SEED
from plan_worlds import indexes_led_by
from sqlalchemy import select
from sqlalchemy import text

from app.core.tenancy import UNSCOPED
from app.models.speaker import Speaker
from app.services.access import permission_queries as pq
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

PAGE = 50
#: A point read (one file, one collection) may touch this many rows at any node.
POINT = 10


def _a_point_read_of_the_shares(db, call) -> dict[str, Any]:
    """A point read that consults ``collection_share``: bounded beyond the small tables, and,
    with sequential scans priced out, every share found by its collection in an index condition
    (so the read stays keyed when a deployment's shares outgrow a page or two)."""
    plan: dict[str, Any] = plan_of(db, call)
    assert scanned_beyond(plan) < POINT, render(plan)
    forced = explain_last(db, call, forced=True)
    assert_scope_in_index_cond(forced, "collection_share", "collection_id")
    return plan


# --- files ----------------------------------------------------------------------------------


def test_a_files_owner_and_tenant_are_one_primary_key_probe(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    by_id = indexes_led_by(db, "media_file", "id")

    assert pq.file_owner_and_org(db, h["org_file_a"]) == (h["big_a"], h["org_a"])
    assert pq.file_organization_id(db, h["personal_file_big_a"]) is None
    for call in (
        lambda: pq.file_owner_and_org(db, h["org_file_a"]),
        lambda: pq.file_organization_id(db, h["org_file_a"]),
    ):
        plan = plan_of(db, call)
        reads_one_of(plan, by_id)
        assert scanned(plan) <= 1, render(plan)


def test_the_best_share_on_a_file_starts_from_its_collection_membership(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    assert pq.best_share_rank_on_file(db, h["shared_file_a"], h["small_member_a"]) > 0
    assert pq.best_share_rank_on_file(db, h["shared_file_a"], h["directory_a"]) == 0
    plan = _a_point_read_of_the_shares(
        db, lambda: pq.best_share_rank_on_file(db, h["shared_file_a"], h["small_member_a"])
    )
    reads_one_of(plan, indexes_led_by(db, "collection_member", "media_file_id"))
    assert_no_seq_scan(plan, "collection_member")


def test_the_pending_removal_check_reads_no_big_table(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    assert pq.owner_pending_removal(db, h["big_a"]) is False
    plan_of(db, lambda: pq.owner_pending_removal(db, h["big_a"]))


def test_who_can_reach_a_file_is_read_through_its_membership(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    reach = pq.users_with_file_access(db, h["shared_file_a"])
    assert sorted(reach) == sorted({h["big_a"], h["small_member_a"]})
    assert pq.users_with_file_access(db, -1) == []
    plan = _a_point_read_of_the_shares(
        db, lambda: pq.users_with_file_access(db, h["shared_file_a"])
    )
    reads_one_of(plan, indexes_led_by(db, "collection_member", "media_file_id"))
    assert_no_seq_scan(plan, "collection_member")


def test_who_can_reach_a_file_is_one_statement_however_many_groups_share_it(
    seed_session, seed_handle
):
    """``get_users_with_file_access`` (chat cache revocation, notifications): it used to read
    each group share's members with a query of its own."""
    from app.services.access.permission_service import PermissionService

    db, h = seed_session, seed_handle
    file_id, owner, org = h["shared_file_a"], h["big_a"], h["org_a"]
    collection = h["shared_collection_a"]
    spare = sql_ids(
        db,
        "SELECT u.id FROM \"user\" u WHERE u.email LIKE 'plan-lib-dir-%' AND NOT EXISTS "
        "(SELECT 1 FROM user_group_member m WHERE m.user_id = u.id) ORDER BY u.id LIMIT 14",
    )
    reach: set[int] = set()
    added: dict[int, list[int]] = {}

    def share_with_groups(size: int) -> None:
        """``size`` new groups of one member each, every one sharing the file's collection."""
        start = sum(map(len, added.values()))
        members = spare[start : start + size]
        added[size] = members
        db.execute(
            text(
                "WITH g AS (INSERT INTO user_group (uuid, name, owner_id, organization_id) "
                "SELECT gen_random_uuid(), 'reach-' || :size || '-' || n, :owner, :org "
                "FROM generate_series(1, :size) AS n RETURNING id), "
                "gm AS (SELECT id, row_number() OVER (ORDER BY id) AS n FROM g), "
                "m AS (INSERT INTO user_group_member (uuid, group_id, user_id, role, source) "
                "SELECT gen_random_uuid(), gm.id, u.uid, 'member', 'manual' FROM gm "
                "JOIN unnest(CAST(:users AS integer[])) WITH ORDINALITY AS u(uid, n) "
                "ON u.n = gm.n) "
                "INSERT INTO collection_share (uuid, collection_id, shared_by_id, target_type, "
                "target_group_id, permission) "
                "SELECT gen_random_uuid(), :collection, :owner, 'group', gm.id, 'viewer' FROM gm"
            ),
            {"size": size, "owner": owner, "org": org, "users": members, "collection": collection},
        )

    def call(size: int) -> None:
        share_with_groups(size)
        reach.clear()
        reach.update(PermissionService.get_users_with_file_access(db, file_id))

    def control(size: int) -> None:
        assert set(added[size]) <= reach, f"control: the {size} new group members not all reached"
        assert len(added[size]) == size

    assert len(spare) == 14
    count_at_two_sizes(call, db.connection(), budget=2, control=control)


def test_a_personal_callers_readable_files_are_index_driven(seed_session, seed_handle):
    """The tag scope's ``select(granted)`` for a personal caller: owned, shared, no org route."""
    db, h = seed_session, seed_handle
    me = h["small_personal"]

    def readable() -> list[int]:
        sub = pq.accessible_file_ids_subquery(me, None)
        return [int(i) for i in db.execute(select(sub)).scalars()]

    ids = readable()
    owned = sql_ids(
        db, "SELECT id FROM media_file WHERE user_id = :u AND organization_id IS NULL", u=me
    )
    assert set(owned) <= set(ids)
    assert len(ids) > len(owned)  # control: the personal share reaches another owner's files
    plan = plan_of(db, readable)
    reads_one_of(plan, indexes_led_by(db, "media_file", "user_id"))


def _share_only_files(db, h: dict[str, Any]) -> tuple[int, int, int]:
    """Three of ``big_a``'s files that ``small_member_a`` cannot read, then two made readable
    by ONE route each: ``(user-shared, group-shared, still unreadable)``.

    The files come from ``restricted_collection_a`` (restricted, not shared with the member), and
    each share goes through a new restricted collection, so the organization route reaches
    neither: only the share arm under test can. Rolled back with the test.
    """
    me, owner, org = h["small_member_a"], h["big_a"], h["org_a"]
    user_shared, group_shared, unreadable = sql_ids(
        db,
        "SELECT media_file_id FROM collection_member WHERE collection_id = :c "
        "ORDER BY media_file_id LIMIT 3",
        c=h["restricted_collection_a"],
    )
    db.execute(
        text(
            "WITH c AS (INSERT INTO collection (uuid, name, user_id, organization_id, visibility) "
            "VALUES (gen_random_uuid(), 'among-user', :owner, :org, 'restricted'), "
            "(gen_random_uuid(), 'among-group', :owner, :org, 'restricted') RETURNING id, name), "
            "g AS (INSERT INTO user_group (uuid, name, owner_id, organization_id) "
            "VALUES (gen_random_uuid(), 'among-group', :owner, :org) RETURNING id), "
            "gm AS (INSERT INTO user_group_member (uuid, group_id, user_id, role, source) "
            "SELECT gen_random_uuid(), g.id, :me, 'member', 'manual' FROM g), "
            "m AS (INSERT INTO collection_member (uuid, collection_id, media_file_id) "
            "SELECT gen_random_uuid(), c.id, CASE c.name WHEN 'among-user' THEN :uf ELSE :gf END "
            "FROM c) "
            "INSERT INTO collection_share (uuid, collection_id, shared_by_id, target_type, "
            "target_user_id, target_group_id, permission) "
            "SELECT gen_random_uuid(), c.id, :owner, "
            "CASE c.name WHEN 'among-user' THEN 'user' ELSE 'group' END, "
            "CASE c.name WHEN 'among-user' THEN CAST(:me AS integer) END, "
            "CASE c.name WHEN 'among-group' THEN (SELECT id FROM g) END, 'viewer' FROM c"
        ),
        {"owner": owner, "org": org, "me": me, "uf": user_shared, "gf": group_shared},
    )
    return user_shared, group_shared, unreadable


def test_a_pick_scoped_readable_set_keeps_each_route_and_reads_only_the_picks(
    seed_session, seed_handle
):
    """``accessible_file_ids_subquery(..., among=)``: each route still admits its pick, a pick
    no route admits is still dropped, the answer equals the whole readable set cut to the picks,
    and the statement reads about as many rows as there are picks, not the readable set."""
    from app.models.media import MediaFile

    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    user_shared, group_shared, unreadable = _share_only_files(db, h)
    owned = sql_ids(
        db,
        "SELECT id FROM media_file WHERE user_id = :u AND organization_id = :o ORDER BY id LIMIT 1",
        u=me,
        o=org,
    )[0]
    other_tenant = sql_ids(
        db, "SELECT id FROM media_file WHERE organization_id = :o ORDER BY id LIMIT 1", o=h["org_b"]
    )[0]
    routes = {
        "owned": owned,
        "user share": user_shared,
        "group share": group_shared,
        "organization collection": h["org_file_a"],
    }
    picks = [*routes.values(), unreadable, other_tenant]
    among = select(MediaFile.id).where(MediaFile.id.in_(picks))

    def scoped() -> set[int]:
        sub = pq.accessible_file_ids_subquery(me, org, among=among)
        return {int(i) for i in db.execute(select(sub)).scalars()}

    everything = {
        int(i) for i in db.execute(select(pq.accessible_file_ids_subquery(me, org))).scalars()
    }
    for route, file_id in routes.items():
        assert file_id in everything, f"control: the {route} route admits its pick"
    assert unreadable not in everything and other_tenant not in everything
    assert scoped() == everything & set(picks) == set(routes.values())

    assert_pick_scoped(db, plan_of(db, scoped), me, len(picks))


def test_the_files_in_a_tenant_scope_a_speaker_read_by_its_owner(seed_session, seed_handle):
    """``file_ids_in_scope`` as the speaker reads compose it (``speaker_label_queries``)."""
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    def in_scope() -> list[int]:
        stmt = select(Speaker.id).where(
            Speaker.user_id == me, Speaker.media_file_id.in_(pq.file_ids_in_scope(h["org_a"]))
        )
        return [int(i) for i in db.execute(stmt).scalars()]

    # Control: nine in ten of a light owner's files are their organization's.
    assert len(in_scope()) == pw.SMALL_FILES * 9 // 10 * pw.SPEAKERS_PER_FILE
    plan = plan_of(db, in_scope)
    assert_scope_in_index_cond(plan, "speaker", "user_id")


def test_a_files_tenants_and_the_viewers_collections_on_a_page(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    page = sql_ids(
        db,
        "SELECT media_file_id FROM collection_member WHERE collection_id = :c "
        "ORDER BY media_file_id LIMIT :n",
        c=h["shared_collection_a"],
        n=PAGE,
    )

    assert {org} == {t for _f, t in pq.file_tenants(db, page)}
    on_files = pq.tenant_collections_on_files(db, page, me, org)
    assert {f for f, _c in on_files} == set(page)
    plan = plan_of(db, lambda: pq.file_tenants(db, page))
    reads_one_of(plan, indexes_led_by(db, "media_file", "id"))
    assert scanned(plan) < 10 * PAGE, render(plan)
    plan = plan_of(db, lambda: pq.tenant_collections_on_files(db, page, me, org))
    reads_one_of(plan, indexes_led_by(db, "collection_member", "media_file_id"))
    assert_no_seq_scan(plan, "collection_member")
    assert scanned(plan) < 10 * PAGE, render(plan)


def test_collections_on_a_page_cost_the_same_statements_for_any_page_size(
    seed_session, seed_handle
):
    from app.services.media_collections.collection_visibility import collections_on_files

    db, h = seed_session, seed_handle
    members = sql_ids(
        db,
        "SELECT media_file_id FROM collection_member WHERE collection_id = :c "
        "ORDER BY media_file_id",
        c=h["shared_collection_a"],
    )
    result: dict[int, Any] = {}

    def call(size: int) -> None:
        result.clear()
        result.update(collections_on_files(db, members[:size], h["small_member_a"], h["org_a"]))

    def control(size: int) -> None:
        assert len(result) == size, f"control: {len(result)} files named, {size} asked"

    count_at_two_sizes(call, db.connection(), budget=3, control=control)


def test_a_collections_first_files_stop_at_the_limit(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    assert len(pq.collection_member_file_uuids(db, h["shared_collection_a"], 101)) == 101
    plan = plan_of(db, lambda: pq.collection_member_file_uuids(db, h["shared_collection_a"], 101))
    reads_one_of(plan, indexes_led_by(db, "collection_member", "collection_id"))
    reads_one_of(plan, indexes_led_by(db, "media_file", "id"))
    assert scanned(plan) < 10 * 101, render(plan)


# --- speaker profiles -----------------------------------------------------------------------


def test_own_and_shared_profiles_are_read_without_scanning_speakers(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]

    owned = pq.owned_profile_ids(db, h["big_a"], org)
    shared = pq.shared_profile_ids(db, me, org)
    assert len(owned) == 200
    assert shared and not shared & pq.owned_profile_ids(db, me, org)
    plan_of(db, lambda: pq.owned_profile_ids(db, h["big_a"], org))
    plan = plan_of(db, lambda: pq.shared_profile_ids(db, me, org))
    reads_one_of(plan, indexes_led_by(db, "speaker", "media_file_id"))


# --- collection ranks -----------------------------------------------------------------------


def test_the_callers_ranks_start_from_their_memberships(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    ranks = dict(pq.collection_ranks(db, me))
    assert ranks[h["shared_collection_a"]] >= 1
    assert h["restricted_collection_a"] not in ranks
    plan = plan_of(db, lambda: pq.collection_ranks(db, me))
    assert_scope_in_index_cond(plan, "organization_membership", "user_id")


def test_one_collection_rank_is_a_primary_key_probe(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    restricted = h["restricted_collection_a"]

    assert pq.collection_rank(db, restricted, h["big_a"]) == 3
    assert pq.collection_rank(db, restricted, h["small_member_a"]) == 0
    assert pq.collection_tenant(db, restricted) == (h["org_a"],)
    uuid = db.execute(text("SELECT uuid FROM collection WHERE id = :c"), {"c": restricted}).scalar()
    assert pq.collection_id_by_uuid(db, uuid) == restricted
    by_id = indexes_led_by(db, "collection", "id")
    plan = _a_point_read_of_the_shares(
        db, lambda: pq.collection_rank(db, restricted, h["small_member_a"])
    )
    reads_one_of(plan, by_id)
    plan = plan_of(db, lambda: pq.collection_tenant(db, restricted))
    reads_one_of(plan, by_id)
    assert scanned(plan) < POINT, render(plan)
    plan = plan_of(db, lambda: pq.collection_id_by_uuid(db, uuid))
    reads_one_of(plan, indexes_led_by(db, "collection", "uuid"))


def test_who_lost_sight_of_a_restricted_collection_reads_three_bounded_sets(
    seed_session, seed_handle
):
    db, h = seed_session, seed_handle

    roles = pq.org_member_roles(db, h["org_b"])
    assert (h["big_b"], "org:member") in roles
    targets = pq.collection_share_targets(db, h["shared_collection_a"])
    assert (h["small_member_a"], None) in targets
    group = pq.group_member_user_ids(db, [h["group_a"]])
    outside = sql_ids(
        db,
        "SELECT u FROM unnest(CAST(:u AS integer[])) AS u WHERE NOT EXISTS (SELECT 1 FROM "
        "organization_membership m WHERE m.user_id = u AND m.organization_id = :o)",
        u=sorted(group),
        o=h["org_a"],
    )
    assert group
    assert outside == []
    plan_of(db, lambda: pq.org_member_roles(db, h["org_b"]))
    plan_of(db, lambda: pq.collection_share_targets(db, h["shared_collection_a"]))
    plan = plan_of(db, lambda: pq.group_member_user_ids(db, [h["group_a"]]))
    assert_scope_in_index_cond(plan, "user_group_member", "group_id")


# --- the organization-collection file route ---------------------------------------------


def _a_point_read_through_the_files_membership(db, call, led_by_file: set[str]) -> None:
    plan = plan_of(db, call)
    reads_one_of(plan, led_by_file)
    assert_no_seq_scan(plan, "collection_member")
    assert scanned(plan) < POINT, render(plan)


@pytest.mark.parametrize("dropped", [False, True], ids=["indexed", "index-dropped"])
def test_opening_a_colleagues_file_is_a_point_read(seed_session, seed_handle, dropped):
    """A member opening an organization file they do not own (``get_file_permission``).

    The negative case drops the membership's ``media_file_id`` indexes inside the test's
    transaction (rolled back): the same assertions must then fail.
    """
    db, h = seed_session, seed_handle
    member, file_id = h["small_member_a"], h["org_file_a"]

    assert pq.file_readable_via_org_collection(db, file_id, member) is True
    assert pq.file_readable_via_org_collection(db, file_id, h["small_member_b"]) is False

    def call() -> bool:
        return pq.file_readable_via_org_collection(db, file_id, member)

    # Resolved before any drop, so the negative case fails on the plan, not on the lookup.
    led_by_file = indexes_led_by(db, "collection_member", "media_file_id")
    if not dropped:
        _a_point_read_through_the_files_membership(db, call, led_by_file)
        return
    for index in sorted(led_by_file):
        db.execute(text(f'DROP INDEX "{index}"'))
    with pytest.raises(AssertionError, match="none of|sequential scan"):
        _a_point_read_through_the_files_membership(db, call, led_by_file)


def test_the_org_route_statement_spans_only_the_callers_organizations(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    member = h["small_member_a"]

    def probe() -> bool:
        stmt = pq.org_collection_file_ids_stmt(member, h["org_a"])
        return bool(db.execute(select(stmt.exists())).scalar())

    personal = select(pq.org_collection_file_ids_stmt(member, None).exists())
    assert db.execute(personal).scalar() is False  # personal scope has no organization route
    assert probe() is True
    plan_of(db, probe)


def test_the_org_collections_a_member_reads_through(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    member = h["small_member_a"]

    readable = pq.org_readable_collection_ids(db, member, h["org_a"])
    assert h["shared_collection_a"] in readable
    assert h["restricted_collection_a"] not in readable
    assert pq.org_readable_collection_ids(db, member, h["org_b"]) == []
    plan = plan_of(db, lambda: pq.org_readable_collection_ids(db, member, h["org_a"]))
    assert_scope_in_index_cond(plan, "organization_membership", "user_id")


# --- what a surface may name ----------------------------------------------------------------


def test_naming_visible_collections_reads_them_by_key(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    ids = [h["shared_collection_a"], h["restricted_collection_a"]]
    uuid = db.execute(
        text("SELECT uuid FROM collection WHERE id = :c"), {"c": h["shared_collection_a"]}
    ).scalar()

    assert pq.collection_ids_in_tenant(db, ids, h["org_a"]) == set(ids)
    assert pq.collection_ids_in_tenant(db, ids, None) == set()
    assert pq.collection_ids_in_tenant(db, ids, UNSCOPED) == set(ids)
    named = pq.collections_by_ids_and_uuids(db, ids, [uuid])
    assert [c.id for c in named] == [h["shared_collection_a"]]
    plan_of(db, lambda: pq.collection_ids_in_tenant(db, ids, h["org_a"]))
    plan_of(db, lambda: pq.collections_by_ids_and_uuids(db, ids, [uuid]))


def test_the_collections_a_member_may_file_into(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    member = h["small_member_a"]

    usable = {c.id for c in pq.usable_collections(db, member, h["org_a"], 2, None)}
    assert h["shared_collection_a"] in usable
    assert h["restricted_collection_a"] not in usable
    plan = plan_of(db, lambda: pq.usable_collections(db, member, h["org_a"], 2, None))
    assert_scope_in_index_cond(plan, "organization_membership", "user_id")


def test_every_statement_of_a_file_permission_check_stays_off_big_tables(seed_session, seed_handle):
    """``PermissionService.get_file_permission`` end to end for a colleague's file."""
    from app.services.access.permission_service import PermissionService

    db, h = seed_session, seed_handle
    member, file_id = h["small_member_a"], h["org_file_a"]

    assert PermissionService.get_file_permission(db, file_id, member) == "viewer"
    plans = plans_of(db, lambda: PermissionService.get_file_permission(db, file_id, member))
    assert plans
    # Beyond the small share tables, as for each point read on its own: that the share lookup
    # is keyed is proven with sequential scans priced out by _a_point_read_of_the_shares.
    for plan in plans:
        assert scanned_beyond(plan) < POINT, render(plan)
    assert_index_used(plans[0])
