"""The collection routes' statements plan over a library-sized world.

Every statement of ``collection_queries`` (names, detail, listing, membership, shares) and the
collection-media page of ``media_collections_membership`` is captured and explained in natural
mode as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``: every file sits in one
collection of its owner, a heavy owner's organization collections hold about 160 files each,
and shares reach light members and groups. Needs Postgres.

Per statement, where it applies: (a) the named index is read, (b) no sequential scan of a big
table, (c) the scope column is in the index condition, (d) no spill and no JIT (``app_plan``),
(e) a page reads fewer than ten pages' worth of rows, (f) a listing page costs the same
statements at two sizes. ``collection``, ``collection_share``, ``user_group`` and
``summary_prompt`` hold a few hundred rows here, as in a real library, so a sequential scan of
them is the planner's right answer; ``collection_member`` holds one row per file and must be
read by an index.
"""

from __future__ import annotations

from typing import Any

import plan_worlds as pw
import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import capture
from app_plan import explain_last
from app_plan import nodes
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.models.collection import Collection
from app.models.media import MediaFile
from app.models.sharing import CollectionShare
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.media_collections import collection_queries as cq
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user")
MEMBERS = (*BIG_TABLES, "collection_member")
PAGE = 20
PAGE_BOUND = 10 * PAGE
POINT = 10


def _plan(db, call) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, MEMBERS)
    return plan


def _plans(db, call) -> list[dict[str, Any]]:
    plans = [app_explain(db, c, analyze=True) for c in capture(db, call)]
    assert plans, "the call issued no statement"
    for plan in plans:
        assert_no_seq_scan(plan, MEMBERS)
    return plans


def _reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def _ids(db, sql: str, **params) -> list[int]:
    return [int(r[0]) for r in db.execute(text(sql), params)]


def _members(db, collection_id: int) -> int:
    return len(
        _ids(db, "SELECT id FROM collection_member WHERE collection_id = :c", c=collection_id)
    )


def _org_collections(db, owner: int, org: int, n: int) -> list[int]:
    return _ids(
        db,
        "SELECT id FROM collection WHERE user_id = :u AND organization_id = :o ORDER BY id "
        "LIMIT :n",
        u=owner,
        o=org,
        n=n,
    )


# --- names and detail ------------------------------------------------------------------------


def test_name_checks_are_bounded_reads_of_the_collection_table(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    shared = db.get(Collection, h["shared_collection_a"])
    assert shared is not None

    assert cq.collection_name_taken_for_creator(db, h["big_a"], h["org_a"], shared.name)
    assert not cq.collection_name_taken_for_creator(db, h["big_a"], h["org_a"], "no-such-name")
    assert not cq.collection_name_taken_in_tenant_of(db, shared, shared.name)
    for call in (
        lambda: cq.collection_name_taken_for_creator(db, h["big_a"], h["org_a"], shared.name),
        lambda: cq.collection_name_taken_in_tenant_of(db, shared, "no-such-name"),
    ):
        _plan(db, call)


def test_a_usable_prompt_is_a_point_read(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    row = db.execute(
        text("SELECT uuid FROM summary_prompt WHERE is_system_default AND is_active LIMIT 1")
    ).first()
    prompt_uuid = str(row[0]) if row else "00000000-0000-0000-0000-000000000000"

    found = cq.find_usable_prompt(db, prompt_uuid, h["big_a"])
    assert (found is not None) == (row is not None)
    plan = _plan(db, lambda: cq.find_usable_prompt(db, prompt_uuid, h["big_a"]))
    assert scanned(plan) < POINT, render(plan)


def test_one_collections_member_page_and_shares_are_index_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    cid = h["shared_collection_a"]
    by_collection = indexes_led_by(db, "collection_member", "collection_id")
    total = _members(db, cid)
    assert total > 5, "the world must hold enough members to need a second page"

    first = cq.collection_member_file_id_page(db, cid, after_file_id=None, limit=5)
    second = cq.collection_member_file_id_page(db, cid, after_file_id=first[-1], limit=5)
    assert len(first) == 5 and first == sorted(first)
    assert second and second[0] > first[-1]
    assert cq.collection_has_shares(db, cid) is True
    for after in (None, first[-1]):
        plan = _plan(
            db,
            lambda after=after: cq.collection_member_file_id_page(
                db, cid, after_file_id=after, limit=5
            ),
        )
        _reads_one_of(plan, by_collection)
        assert_scope_in_index_cond(plan, "collection_member", "collection_id")
        assert rows_read(plan, "collection_member") <= 5 + POINT, render(plan)
    _plan(db, lambda: cq.collection_has_shares(db, cid))


def _held_probe_reads_by_index(db, cid: int, call) -> None:
    """The probe reads the collection's members or the held files, each by an index, and never
    the library: either side may drive (the members by ``collection_id``, or the rare held files
    probing the members by ``media_file_id``), so the bound is their sizes, not an index name."""
    plan = _plan(db, call)
    flagged = int(
        db.execute(
            text("SELECT count(*) FROM media_file WHERE is_quarantined OR legal_hold")
        ).scalar_one()
    )
    for column in ("collection_id", "media_file_id"):
        if any(column in c for c in _index_conds(plan, "collection_member")):
            break
    else:
        raise AssertionError(f"collection_member is not read by a key\n{render(plan)}")
    assert rows_read(plan, "collection_member") <= _members(db, cid) + POINT, render(plan)
    assert rows_read(plan, "media_file") <= _members(db, cid) + flagged + POINT, render(plan)


def _index_conds(plan: dict[str, Any], table: str) -> list[str]:
    return [
        str(n.get("Index Cond", ""))
        for n in nodes(plan)
        if n.get("Relation Name") == table or table in str(n.get("Index Name", ""))
    ]


def test_the_held_member_probe_reads_the_collections_members_by_index(seed_session, seed_handle):
    from app.services.holds.content_hold_queries import held_member_file_ids

    db, h = seed_session, seed_handle
    cid = h["shared_collection_a"]
    assert held_member_file_ids(db, cid, limit=5) == []
    _held_probe_reads_by_index(db, cid, lambda: held_member_file_ids(db, cid, limit=5))

    held = _ids(
        db,
        "SELECT media_file_id FROM collection_member WHERE collection_id = :c "
        "ORDER BY media_file_id LIMIT 2",
        c=cid,
    )
    savepoint = db.begin_nested()
    try:
        db.execute(
            text("UPDATE media_file SET legal_hold = true WHERE id = ANY(:ids)"), {"ids": held}
        )
        assert held_member_file_ids(db, cid, limit=5) == held
        assert held_member_file_ids(db, cid, limit=1) == held[:1]
        _held_probe_reads_by_index(db, cid, lambda: held_member_file_ids(db, cid, limit=5))
    finally:
        savepoint.rollback()


# --- listing ---------------------------------------------------------------------------------


def test_a_page_of_collections_reads_their_members_by_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    page = _org_collections(db, h["big_a"], h["org_a"], PAGE)
    members = sum(_members(db, c) for c in page)

    counts = cq.visible_media_counts(db, page, include_quarantined=False)
    assert set(counts) == set(page) and sum(counts.values()) <= members
    plan = _plan(db, lambda: cq.visible_media_counts(db, page, include_quarantined=False))
    _reads_one_of(plan, indexes_led_by(db, "collection_member", "collection_id"))
    assert rows_read(plan, "media_file") <= members, render(plan)
    assert rows_read(plan, "collection_member") <= members, render(plan)


def test_the_usage_order_counts_the_candidates_members_by_index(seed_session, seed_handle):
    """``sort=usage``: one statement counts each candidate's visible members through the
    ``collection_member.collection_id`` index and orders by (count, id); the candidates are the
    caller's accessible collections, so nothing reads past their members."""
    db, h = seed_session, seed_handle
    org = h["org_a"]
    page = _org_collections(db, h["big_a"], org, PAGE)
    members = sum(_members(db, c) for c in page)
    tenant = Collection.organization_id == org

    ids, counts, cursor = cq.page_ids_by_usage(
        db, page, [tenant], include_quarantined=False, cursor=None, limit=5
    )
    assert len(ids) == 5 and cursor is not None
    assert [counts[i] for i in ids] == sorted((counts[i] for i in ids), reverse=True)
    plan = _plan(
        db,
        lambda: cq.page_ids_by_usage(
            db, page, [tenant], include_quarantined=False, cursor=cursor, limit=5
        ),
    )
    _reads_one_of(plan, indexes_led_by(db, "collection_member", "collection_id"))
    assert rows_read(plan, "collection_member") <= members, render(plan)
    assert rows_read(plan, "media_file") <= members, render(plan)


def test_the_listing_reads_are_bounded_by_the_page(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["small_member_a"], h["org_a"]
    page = _org_collections(db, h["big_a"], org, PAGE)
    tenant = Collection.organization_id == org

    assert sorted(r[0] for r in cq.labels_for_ids(db, page)) == sorted(page)
    assert cq.ids_matching(db, page, tenant) == set(page)
    assert cq.ids_in_tenant_of_user(db, page, me, org) == set(page)
    assert cq.page_matching_ids(db, page, tenant, after_id=None, limit=5) == sorted(page)[:6]
    owned = cq.collections_with_owners(db, page)
    assert {c.user_id for c in owned} == {h["big_a"]}
    assert all(c.user is not None for c in owned)
    listed = cq.collections_for_listing(db, page, tenant)
    assert {c.id for c in listed} == set(page)
    assert set(cq.share_counts(db, page)) <= set(page)
    first = db.get(Collection, page[0])
    assert first is not None
    name = first.name
    assert cq.ids_named_among(db, set(page), name.upper()) == [page[0]]
    for call in (
        lambda: cq.labels_for_ids(db, page),
        lambda: cq.ids_matching(db, page, tenant),
        lambda: cq.ids_in_tenant_of_user(db, page, me, org),
        lambda: cq.page_matching_ids(db, page, tenant, after_id=page[2], limit=5),
        lambda: cq.collections_with_owners(db, page),
        lambda: cq.collections_for_listing(db, page, tenant),
        lambda: cq.share_counts(db, page),
        lambda: cq.ids_named_among(db, set(page), name),
    ):
        for plan in _plans(db, call):
            assert scanned(plan) < pw.DIRECTORY_USERS // 10, render(plan)


def test_the_shares_reaching_a_member_start_from_their_memberships(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]
    page = _org_collections(db, h["big_a"], h["org_a"], 40)

    shares = cq.shares_reaching_user(db, page, me)
    assert h["shared_collection_a"] in {s.collection_id for s in shares}
    for plan in _plans(db, lambda: cq.shares_reaching_user(db, page, me)):
        assert scanned(plan) < PAGE_BOUND, render(plan)


def test_collections_holding_a_selection_read_the_files_memberships(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org = h["big_a"], h["org_a"]
    files = _ids(
        db,
        "SELECT id FROM media_file WHERE user_id = :u AND organization_id = :o ORDER BY id "
        "LIMIT :n",
        u=me,
        o=org,
        n=PAGE,
    )

    held = cq.collections_holding_files(db, files, user_id=me, organization_id=org)
    assert sum(n for _c, n in held) == len(files)
    plans = _plans(
        db, lambda: cq.collections_holding_files(db, files, user_id=me, organization_id=org)
    )
    _reads_one_of(plans[-1], indexes_led_by(db, "collection_member", "media_file_id"))
    assert rows_read(plans[-1], "collection_member") <= 2 * len(files), render(plans[-1])


def test_a_listing_page_costs_the_same_statements_for_any_size(seed_session, seed_handle):
    from app.api.endpoints.media_collections.media_collections_listing import list_collections

    db, h = seed_session, seed_handle
    me = db.get(User, h["small_member_a"])
    assert me is not None
    ctx = RequestContext(user=me, org_id=h["org_a"], org_role="org:member")
    got: list[Any] = []

    def call(size: int) -> None:
        page = list_collections(
            ownership="all", cursor=None, limit=size, db=db, current_user=me, ctx=ctx
        )
        got[:] = page.items

    def control(size: int) -> None:
        assert len(got) == size, f"control: {len(got)} collections listed, {size} asked"

    count_at_two_sizes(call, db.connection(), budget=12, control=control)


# --- membership ------------------------------------------------------------------------------


def test_membership_writes_and_lookups_are_bounded_by_the_selection(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, cid = h["big_a"], h["shared_collection_a"]
    rows = db.execute(
        text(
            "SELECT m.id, m.uuid FROM media_file m JOIN collection_member cm "
            "ON cm.media_file_id = m.id WHERE cm.collection_id = :c ORDER BY m.id LIMIT :n"
        ),
        {"c": cid, "n": PAGE},
    ).all()
    ids, uuids = [int(r[0]) for r in rows], [r[1] for r in rows]

    assert {f.id for f in cq.files_in_scope(db, uuids, MediaFile.user_id == me)} == set(ids)
    assert cq.existing_member_ids(db, cid, ids) == set(ids)
    assert {r[0] for r in cq.resolve_file_ids(db, uuids, owner_user_id=me)} == set(ids)
    for call in (
        lambda: cq.files_in_scope(db, uuids, MediaFile.user_id == me),
        lambda: cq.existing_member_ids(db, cid, ids),
        lambda: cq.resolve_file_ids(db, uuids, owner_user_id=None),
        lambda: cq.remove_members(db, cid, ids[:3]),
    ):
        plan = _plan(db, call)
        assert scanned(plan) < PAGE_BOUND, render(plan)


def test_a_collections_media_page_reads_its_members_then_sorts_the_page(seed_session, seed_handle):
    """``GET /collections/{uuid}/media``: the collection's members by index, then the gallery's
    own keyset page over them (``gallery_page``)."""
    from app.api.endpoints.files.listing import _list_load_options
    from app.services.files.file_route_queries import gallery_page

    db, h = seed_session, seed_handle
    cid = h["shared_collection_a"]
    members = _members(db, cid)
    live = len(
        _ids(
            db,
            "SELECT m.id FROM media_file m JOIN collection_member cm ON cm.media_file_id = m.id "
            "WHERE cm.collection_id = :c AND m.deleted_at IS NULL",
            c=cid,
        )
    )

    def page(cursor: str | None = None) -> tuple[list[Any], str | None, int | None]:
        base = cq.collection_files_query(db, cid, _list_load_options())
        base = base.filter(MediaFile.deleted_at.is_(None))
        return gallery_page(
            base, sort_by="upload_time", sort_order="desc", cursor=cursor, limit=PAGE
        )

    rows, cursor, total = page()
    assert len(rows) == PAGE and total == live
    for page_cursor in (None, cursor):
        plans = [
            app_explain(db, c, analyze=True) for c in capture(db, lambda c=page_cursor: page(c))
        ]
        first = plans[0]
        assert_no_seq_scan(first, MEMBERS)
        assert_scope_in_index_cond(first, "collection_member", "collection_id")
        assert rows_read(first, "media_file") <= members, render(first)


# --- shares ----------------------------------------------------------------------------------


def test_share_lookups_and_their_audiences_are_index_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    cid = h["shared_collection_a"]
    collection = db.get(Collection, cid)
    assert collection is not None
    user_share = db.execute(
        text(
            "SELECT id FROM collection_share WHERE collection_id = :c AND target_type = 'user' "
            "LIMIT 1"
        ),
        {"c": cid},
    ).scalar_one()
    share = cq.load_share(db, int(user_share))
    assert isinstance(share, CollectionShare) and share.target_user_id == h["small_member_a"]

    assert cq.share_target_user_ids(db, share, collection) == [h["small_member_a"]]
    assert cq.is_organization_member(db, h["org_a"], h["small_member_a"]) is True
    assert cq.share_to_user_exists(db, cid, h["small_member_a"]) is True
    assert cq.share_to_group_exists(db, cid, h["group_a"]) is False
    members = cq.group_member_user_ids(db, h["group_a"])
    assert members and len(members) < pw.DIRECTORY_USERS // 10
    for call in (
        lambda: cq.load_share(db, int(user_share)),
        lambda: cq.share_target_user_ids(db, share, collection),
        lambda: cq.share_to_user_exists(db, cid, h["small_member_a"]),
        lambda: cq.share_to_group_exists(db, cid, h["group_a"]),
    ):
        # A point read of the big tables; ``collection_share`` and ``user_group`` are the
        # small tables this module's docstring lets the planner read whole.
        plan = _plan(db, call)
        for table in MEMBERS:
            assert rows_read(plan, table) < POINT, f"{table}\n{render(plan)}"
    plan = _plan(db, lambda: cq.is_organization_member(db, h["org_a"], h["small_member_a"]))
    assert_scope_in_index_cond(plan, "organization_membership", "user_id")
    plan = _plan(db, lambda: cq.group_member_user_ids(db, h["group_a"]))
    assert_scope_in_index_cond(plan, "user_group_member", "group_id")


def test_an_organizations_members_are_read_by_the_organization_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    members = cq.organization_member_user_ids(db, h["org_a"])
    assert {h["big_a"], h["small_member_a"]} <= members
    plan = _plan(db, lambda: cq.organization_member_user_ids(db, h["org_a"]))
    assert_scope_in_index_cond(plan, "organization_membership", "organization_id")


def test_the_tenant_predicate_names_the_creators_collections(seed_session, seed_handle):
    """``collection_tenant_pred`` composes into the name checks above; personal scope keeps
    personal collections only."""
    db, h = seed_session, seed_handle
    personal = _ids(
        db,
        "SELECT id FROM collection WHERE user_id = :u AND organization_id IS NULL",
        u=h["small_personal"],
    )

    assert personal, "control: the personal owner has personal collections"
    found = cq.ids_in_tenant_of_user(db, personal, h["small_personal"], None)
    assert found == set(personal)
    assert cq.ids_in_tenant_of_user(db, personal, h["small_member_a"], None) == set()
