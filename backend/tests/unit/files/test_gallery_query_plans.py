"""The gallery (``GET /files``), its facets and its owner list plan over a library-sized world.

Every statement a gallery page issues (the page, its eager loads, the first-page count), the
metadata facets (``gallery_queries.get_metadata_filters``), the owner facet
(``get_accessible_owners``) and the filter subqueries (``files_with_all_tags``,
``speaker_matches``) are captured and explained in natural mode as the request role
(``app_plan``) over ``plan_worlds.LIBRARY_SEED``: two heavy owners of 20,000 files beside 50
light ones, two organizations, statistics included. Needs Postgres.

Per statement, where it applies: (a) the named index is read, (b) no sequential scan of a big
table, (c) the tenant column is in the index condition of the table it scopes, (d) no spill and
no JIT (``app_plan`` refuses both), (e) a page reads fewer than ten pages' worth of rows, (f) the
statements of a formatted page do not grow with its size.

Two shapes are judged on their real size rather than (b) and (e), and say so where they are
asserted. An AGGREGATE over a caller's whole set (the first-page total, the facets, the owner
list) reads that set: a heavy owner holds 40% of this library, and reading 40% of a table once
is a sequential scan by the planner's right choice, so those assert one pass and no per-row
subplan instead. The ``all``/``shared`` views compose ``accessible_file_ids_subquery``, whose
organization-collection branch legitimately reaches about 19,000 files for a member of a large
organization; that set is built once (no correlated subplan, no spill), from index reads on the
caller's memberships, and the page on top of it stays bounded.
"""

from __future__ import annotations

import re
from typing import Any

import plan_worlds as pw
import pytest
import sqlalchemy as sa
from app_plan import Captured
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_scope_in_index_cond
from app_plan import capture
from app_plan import render
from app_plan import rows_read
from app_plan import scanned
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

from app.db.list_indexes import TAKEDOWN_REVIEW_INDEXES
from app.models.media import MediaFile
from app.models.user import User
from app.services.access.platform_access import TenancyMode
from app.services.access.platform_bypass import PlatformBypass
from app.services.access.request_context import RequestContext
from app.services.files import gallery_queries as gq
from app.services.files.file_availability import exclude_unavailable
from app.services.files.file_list_filters import apply_all_filters
from app.services.files.file_route_queries import gallery_base_query
from app.services.files.file_route_queries import gallery_page
from app.services.files.hidden_media_service import apply_hidden_mode
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user")
PAGE = 50
#: Rows a page may read at any node: ten pages' worth (assertion (e)).
PAGE_BOUND = 10 * PAGE
GALLERY_UPLOAD_INDEX = "ix_media_file_user_upload_time_id"
#: The other sorts of the gallery's sort menu, each with the (owner, key, id) index it walks.
SORT_INDEXES = {
    "completed_at": "ix_media_file_user_completed_at_id",
    "filename": "ix_media_file_user_filename_id",
    "duration": "ix_media_file_user_duration_id",
    "file_size": "ix_media_file_user_file_size_id",
}
NO_FILTERS: dict[str, Any] = {
    "search": None,
    "tag": None,
    "speaker": None,
    "from_date": None,
    "to_date": None,
    "min_duration": None,
    "max_duration": None,
    "min_file_size": None,
    "max_file_size": None,
    "file_type": None,
    "status": None,
    "transcript_search": None,
    "held": None,
    "imported": None,
    "owner_user_ids": None,
    "speaker_name_hidden": None,
}


def _load_options() -> list[Any]:
    from app.api.endpoints.files.listing import _list_load_options

    return _list_load_options()


def _gallery(
    db,
    user_id: int,
    org: int | None,
    *,
    ownership: str = "mine",
    sees_all: bool = False,
    sort_by: str = "upload_time",
    sort_order: str = "desc",
    cursor: str | None = None,
    limit: int = PAGE,
    **filters: Any,
) -> tuple[list[Any], str | None, int | None]:
    """One gallery page built the way ``list_media_files`` builds it."""
    base, owner = gallery_base_query(
        db,
        _load_options(),
        user_id=user_id,
        org_scope=org,
        ownership=ownership,
        sees_all=sees_all,
    )
    base = exclude_unavailable(base, include_quarantined=sees_all)
    base = apply_hidden_mode(base, user_id, "exclude")
    chosen = {
        **NO_FILTERS,
        **filters,
        "user_id": owner,
        "organization_id": org,
        "include_quarantined": sees_all,
    }
    return gallery_page(
        apply_all_filters(base, chosen),
        sort_by=sort_by,
        sort_order=sort_order,
        cursor=cursor,
        limit=limit,
    )


def _explained(db, call) -> list[tuple[Captured, dict[str, Any]]]:
    captured = capture(db, call)
    assert captured, "the call issued no statement"
    return [(c, app_explain(db, c, analyze=True)) for c in captured]


def _page_plan(db, call) -> dict[str, Any]:
    """The page statement's plan (the first statement a gallery page issues)."""
    (_, plan), *_ = _explained(db, call)
    return plan


def _reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def _bounded_page(plan: dict[str, Any]) -> None:
    assert_no_seq_scan(plan, BIG_TABLES)
    assert scanned(plan) < PAGE_BOUND, render(plan)


def _table_rows(db, table: str) -> int:
    return int(db.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one())


def _no_per_row_subplan(plan: dict[str, Any]) -> None:
    """Every subplan runs once (a hashed or init plan), never once per outer row."""
    looped = [
        n.get("Subplan Name")
        for n in _nodes(plan)
        if n.get("Parent Relationship") == "SubPlan" and int(n.get("Actual Loops", 1)) > 1
    ]
    assert not looped, f"per-row subplans {looped}\n{render(plan)}"


def _nodes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    from app_plan import nodes

    return list(nodes(plan))


def _scoped_or_key_probes(plan: dict[str, Any], db) -> None:
    """Every ``media_file`` scan finds its rows by the owner (the tenant scope), reads the few
    taken-down or held files through their partial index, or probes one row per loop by key:
    the held count starts from the held files and probes each by id, the owner filter on that
    row deciding whether it counts."""
    takedown = {spec.name for spec in TAKEDOWN_REVIEW_INDEXES}
    flagged = int(
        db.execute(
            text("SELECT count(*) FROM media_file WHERE is_quarantined OR legal_hold")
        ).scalar_one()
    )
    scans = [n for n in _nodes(plan) if n.get("Relation Name") == "media_file"]
    assert scans, render(plan)
    for scan in scans:
        if re.fullmatch(r"\(id = [\w.]+\)", str(scan.get("Index Cond", ""))):
            assert int(scan.get("Actual Rows", 0)) <= 1, render(plan)
        elif scan.get("Index Name") in takedown:
            assert rows_read(scan, "media_file") <= flagged, render(plan)
        else:
            assert_scope_in_index_cond(scan, "media_file", "user_id")


def _aggregate(plan: dict[str, Any], db, *, passes: int) -> None:
    """An aggregate over a caller's set reads ``media_file`` at most ``passes`` times over and
    runs no subplan per row (``passes`` counts the statement's own references to the set)."""
    _no_per_row_subplan(plan)
    assert rows_read(plan, "media_file") <= passes * _table_rows(db, "media_file"), render(plan)


# --- "mine", the default view ---------------------------------------------------------------


@pytest.mark.parametrize("owner", ["big_a", "small_member_a"])
def test_mine_in_its_default_sort_walks_the_owner_upload_index(seed_session, seed_handle, owner):
    db, h = seed_session, seed_handle
    me = h[owner]

    rows, cursor, total = _gallery(db, me, h["org_a"])
    assert len(rows) == PAGE and cursor is not None and total is not None
    assert {r.user_id for r in rows} == {me}
    for call in (
        lambda: _gallery(db, me, h["org_a"]),
        lambda: _gallery(db, me, h["org_a"], cursor=cursor),
    ):
        plan = _page_plan(db, call)
        assert_index_used(plan, GALLERY_UPLOAD_INDEX)
        assert_scope_in_index_cond(plan, "media_file", "user_id")
        _bounded_page(plan)


@pytest.mark.parametrize("sort_by", sorted(SORT_INDEXES))
@pytest.mark.parametrize("sort_order", ["desc", "asc"])
def test_every_other_sort_of_a_heavy_owner_is_a_bounded_index_walk(
    seed_session, seed_handle, sort_by, sort_order
):
    """A heavy owner sorting by size, length, name or completion: each keyset page walks an
    (owner, key, id) index instead of reading all 18,000 of the owner's files and sorting."""
    db, h = seed_session, seed_handle
    me = h["big_a"]

    rows, cursor, _total = _gallery(db, me, h["org_a"], sort_by=sort_by, sort_order=sort_order)
    assert len(rows) == PAGE and cursor is not None
    for page_cursor in (None, cursor):
        plan = _page_plan(
            db,
            lambda c=page_cursor: _gallery(
                db, me, h["org_a"], sort_by=sort_by, sort_order=sort_order, cursor=c
            ),
        )
        assert_index_used(plan, SORT_INDEXES[sort_by])
        assert_scope_in_index_cond(plan, "media_file", "user_id")
        _bounded_page(plan)


def test_a_pages_eager_loads_read_only_that_pages_rows(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["big_a"]

    plans = _explained(db, lambda: _gallery(db, me, h["org_a"], cursor=None))
    speakers = [p for c, p in plans if "FROM speaker" in c.statement]
    assert len(speakers) == 1, [c.statement[:80] for c, _ in plans]
    _reads_one_of(speakers[0], indexes_led_by(db, "speaker", "media_file_id"))
    assert_no_seq_scan(speakers[0], BIG_TABLES)
    assert scanned(speakers[0]) <= 2 * PAGE * pw.SPEAKERS_PER_FILE, render(speakers[0])


def test_the_first_page_total_reads_the_owners_files_once(seed_session, seed_handle):
    """The total is an aggregate over the owner's set: a light owner's is index-driven; the
    heavy owner holds 40% of the library, so theirs is one pass with no per-row subplan."""
    db, h = seed_session, seed_handle

    for owner in ("small_member_a", "big_a"):
        plans = _explained(db, lambda o=h[owner]: _gallery(db, o, h["org_a"]))
        counts = [p for c, p in plans if "count(" in c.statement.lower()]
        assert len(counts) == 1, [c.statement[:80] for c, _ in plans]
        _aggregate(counts[0], db, passes=1)
        if owner == "small_member_a":
            assert_no_seq_scan(counts[0], BIG_TABLES)
            assert_scope_in_index_cond(counts[0], "media_file", "user_id")


def test_a_formatted_page_costs_the_same_statements_for_any_page_size(seed_session, seed_handle):
    from app.api.endpoints.files.listing import _format_list_page

    db, h = seed_session, seed_handle
    me = db.get(User, h["small_member_a"])
    assert me is not None
    ctx = RequestContext(user=me, org_id=h["org_a"], org_role="org:member")
    served: list[Any] = []

    def call(size: int) -> None:
        rows, _cursor, _total = _gallery(db, me.id, h["org_a"], limit=size)
        served[:] = _format_list_page(db, rows, ctx)

    def control(size: int) -> None:
        assert len(served) == size, f"control: {len(served)} files formatted, {size} asked"

    count_at_two_sizes(call, db.connection(), budget=12, control=control)


# --- filters ---------------------------------------------------------------------------------


def test_a_speaker_filter_probes_each_files_speakers_by_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    rows, _cursor, _total = _gallery(db, me, h["org_a"], speaker=["SPEAKER_03"])
    assert len(rows) == PAGE
    plan = _page_plan(db, lambda: _gallery(db, me, h["org_a"], speaker=["SPEAKER_03"]))
    _reads_one_of(plan, indexes_led_by(db, "speaker", "media_file_id"))
    assert_scope_in_index_cond(plan, "media_file", "user_id")
    _bounded_page(plan)


def test_a_tag_filter_reads_the_tags_files_through_the_tag_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]
    tag = "lib-org-tag-1"
    carrying = int(
        db.execute(
            text(
                "SELECT count(*) FROM file_tag ft JOIN tag t ON t.id = ft.tag_id WHERE t.name = :n"
            ),
            {"n": tag},
        ).scalar_one()
    )

    rows, _cursor, _total = _gallery(db, me, h["org_a"], tag=[tag])
    assert rows, "control: the light member carries the tag on some files"
    plan = _page_plan(db, lambda: _gallery(db, me, h["org_a"], tag=[tag]))
    _reads_one_of(plan, indexes_led_by(db, "file_tag", "tag_id"))
    assert_no_seq_scan(plan, (*BIG_TABLES, "file_tag"))
    assert scanned(plan) <= 2 * carrying + PAGE_BOUND, render(plan)


def test_the_owner_filter_resolves_uuids_by_their_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    uuid = db.execute(text('SELECT uuid FROM "user" WHERE id = :u'), {"u": h["big_a"]}).scalar()

    assert gq.resolve_owner_user_ids(db, [uuid]) == [h["big_a"]]
    plans = _explained(db, lambda: gq.resolve_owner_user_ids(db, [uuid]))
    (_, plan) = plans[-1]
    _reads_one_of(plan, indexes_led_by(db, "user", "uuid"))
    assert_no_seq_scan(plan, BIG_TABLES)
    assert scanned(plan) <= 1, render(plan)


def test_the_filter_subqueries_compose_into_the_page_statement(seed_session, seed_handle):
    """``files_with_all_tags`` and ``speaker_matches`` are composed, never run on their own:
    both land in the one page statement."""
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    plans = _explained(
        db,
        lambda: _gallery(db, me, h["org_a"], tag=["lib-org-tag-1"], speaker=["SPEAKER_01"]),
    )
    page = plans[0][0].statement
    assert "file_tag" in page and "FROM speaker" in page, page
    for _captured, plan in plans:
        assert_no_seq_scan(plan, (*BIG_TABLES, "file_tag"))
    having = str(gq.files_with_all_tags(["a", "b"]).compile(dialect=postgresql.dialect()))
    assert "HAVING count(distinct(tag.name)) = " in having, having
    correlated = str(
        select(MediaFile.id)
        .where(gq.speaker_matches(sa.true()))
        .compile(dialect=postgresql.dialect())
    )
    assert "FROM speaker \nWHERE speaker.media_file_id = media_file.id" in correlated, correlated


# --- "all" and "shared": the accessible-file composition -------------------------------------


@pytest.mark.parametrize("ownership", ["all", "shared"])
def test_a_members_accessible_view_builds_its_set_once_and_pages_on_top(
    seed_session, seed_handle, ownership
):
    """``accessible_file_ids_subquery`` in organization scope for a light member of A: their
    own files, the collections shared with them, and every unrestricted organization
    collection (about 19,000 files of the heavy owner). The set is built once, from the
    member's memberships by index, and never per outer row."""
    db, h = seed_session, seed_handle
    me = h["small_member_a"]
    reachable = int(
        db.execute(
            text("SELECT count(*) FROM media_file WHERE organization_id = :o"), {"o": h["org_a"]}
        ).scalar_one()
    )

    rows, cursor, total = _gallery(db, me, h["org_a"], ownership=ownership)
    assert len(rows) == PAGE and cursor is not None
    assert total is not None and total > 10_000  # control: the organization route is open
    if ownership == "shared":
        assert me not in {r.user_id for r in rows}
    plan = _page_plan(db, lambda: _gallery(db, me, h["org_a"], ownership=ownership))
    _no_per_row_subplan(plan)
    assert_scope_in_index_cond(plan, "organization_membership", "user_id")
    # The set is a fifth of a multi-tenant library and 40% of this one: a hash join over one
    # read of media_file is fair; reading it per branch more than twice, or per row, is not.
    assert rows_read(plan, "media_file") <= 2 * _table_rows(db, "media_file"), render(plan)
    assert reachable > 10_000, "control: organization A holds the heavy owner's files"


def test_a_personal_callers_accessible_view_is_index_driven(seed_session, seed_handle):
    """Personal scope has no organization route: owned plus personal shares only. The shares
    drive the read: each share's members are probed by key, never every personal file of the
    instance hashed against them (the OR of the two share targets did that, 7,880 rows)."""
    db, h = seed_session, seed_handle
    me = h["small_personal"]
    reachable = int(
        db.execute(
            text(
                "SELECT count(*) FROM media_file WHERE organization_id IS NULL AND (user_id = :u "
                "OR id IN (SELECT m.media_file_id FROM collection_member m JOIN collection_share s "
                "ON s.collection_id = m.collection_id WHERE s.target_user_id = :u))"
            ),
            {"u": me},
        ).scalar_one()
    )

    rows, _cursor, _total = _gallery(db, me, None, ownership="all")
    assert rows and len({r.user_id for r in rows}) > 1  # control: the share reaches a neighbour
    plan = _page_plan(db, lambda: _gallery(db, me, None, ownership="all"))
    _no_per_row_subplan(plan)
    assert_no_seq_scan(plan, BIG_TABLES)
    # Each reachable file is read at most twice (its arm, then the page's probe), plus a page.
    assert rows_read(plan, "media_file") <= 2 * reachable + PAGE, render(plan)
    assert reachable < PAGE_BOUND, "control: a personal caller reaches a few hundred files"


def test_an_org_wide_view_walks_upload_order_inside_the_tenant(seed_session, seed_handle):
    """The ``sees_all`` branch (an organization grant): every file of the tenant, newest first.

    The grant holder is a light member: the tenant's newest uploads are all the heavy owner's,
    so the page shows files the caller does not own."""
    db, h = seed_session, seed_handle
    admin = h["small_member_a"]

    rows, cursor, _total = _gallery(db, admin, h["org_a"], sees_all=True)
    assert len(rows) == PAGE and cursor is not None
    assert {r.organization_id for r in rows} == {h["org_a"]}
    assert any(r.user_id != admin for r in rows)  # control: not only the caller's own files
    for page_cursor in (None, cursor):
        plan = _page_plan(
            db, lambda c=page_cursor: _gallery(db, admin, h["org_a"], sees_all=True, cursor=c)
        )
        _bounded_page(plan)


# --- facets ----------------------------------------------------------------------------------


@pytest.mark.parametrize("ownership", ["mine", "all"])
def test_the_metadata_facets_read_the_callers_set_once(seed_session, seed_handle, ownership):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    facets = gq.get_metadata_filters(db, me, ownership, organization_id=h["org_a"])
    assert set(facets["languages"]) <= {"en", "es", "de", "fr", "ja"}
    assert facets["languages"], "control: the caller's files carry languages"
    plans = _explained(
        db, lambda: gq.get_metadata_filters(db, me, ownership, organization_id=h["org_a"])
    )
    assert len(plans) == 2, [c.statement[:80] for c, _ in plans]
    for _captured, plan in plans:
        # The range statement reads the set twice (the ranges and the held count); the "all"
        # set is the accessible union, which reads media_file in two of its branches.
        _aggregate(plan, db, passes=2 if ownership == "mine" else 4)
        if ownership == "mine":
            assert_no_seq_scan(plan, BIG_TABLES)
            _scoped_or_key_probes(plan, db)


def test_the_owner_facet_reads_owner_ids_first_and_users_by_key(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me = h["small_member_a"]

    owners = gq.get_accessible_owners(db, me, organization_id=h["org_a"])
    assert {me, h["big_a"]} <= {u.id for u in owners}
    assert len(owners) <= gq.OWNER_FACET_LIMIT
    (_, plan), *_ = _explained(
        db, lambda: gq.get_accessible_owners(db, me, organization_id=h["org_a"])
    )
    _aggregate(plan, db, passes=2)
    _reads_one_of(plan, indexes_led_by(db, "user", "id"))
    assert rows_read(plan, "user") <= gq.OWNER_FACET_LIMIT * 2, render(plan)


def test_a_single_tenant_admins_owner_facet_spans_its_tenant_only(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    db.execute(text("UPDATE \"user\" SET role = 'admin' WHERE id = :u"), {"u": h["big_a"]})
    admin = db.get(User, h["big_a"], populate_existing=True)
    assert admin is not None
    grant = PlatformBypass(user=admin, mode=TenancyMode.SINGLE)
    assert grant.sees_all_in_scope

    owners = gq.get_accessible_owners(db, h["big_a"], organization_id=h["org_a"], bypass=grant)
    assert h["big_b"] not in {u.id for u in owners}
    assert h["small_member_a"] in {u.id for u in owners}
    (_, plan), *_ = _explained(
        db,
        lambda: gq.get_accessible_owners(db, h["big_a"], organization_id=h["org_a"], bypass=grant),
    )
    _aggregate(plan, db, passes=1)
    assert rows_read(plan, "user") <= gq.OWNER_FACET_LIMIT * 2, render(plan)


def test_a_chat_tag_scope_composes_the_accessible_set_once(seed_session, seed_handle):
    """Chat scope by tag (``context_resolver._resolve_tags``): the files a member can read that
    carry the tag, through the same ``accessible_file_ids_subquery`` in organization scope."""
    from app.services.chat.context_resolver import _resolve_tags

    db, h = seed_session, seed_handle
    me = db.get(User, h["small_member_a"])
    assert me is not None
    ctx = RequestContext(user=me, org_id=h["org_a"], org_role="org:member")
    tag = "lib-org-tag-1"
    in_org = int(
        db.execute(
            text(
                "SELECT count(DISTINCT ft.media_file_id) FROM file_tag ft "
                "JOIN tag t ON t.id = ft.tag_id JOIN media_file m ON m.id = ft.media_file_id "
                "WHERE t.name = :n AND m.organization_id = :o"
            ),
            {"n": tag, "o": h["org_a"]},
        ).scalar_one()
    )

    found = _resolve_tags(db, ctx, [tag])
    assert 0 < len(found) <= in_org  # control: the organization route reaches the tag's files
    plans = _explained(db, lambda: _resolve_tags(db, ctx, [tag]))
    assert len(plans) == 1
    (_, plan) = plans[0]
    _no_per_row_subplan(plan)
    assert_scope_in_index_cond(plan, "organization_membership", "user_id")
    assert rows_read(plan, "media_file") <= 2 * _table_rows(db, "media_file"), render(plan)


def test_the_hold_and_quarantine_flags_are_not_null(seed_session):
    """``held_file_ids`` and ``unavailable_pred`` test the bare flags so the takedown partial
    index (``is_quarantined OR legal_hold``) serves them; that equals ``IS TRUE``, also under
    ``NOT``, only while neither column can hold NULL (v370 created both NOT NULL)."""
    nullable = dict(
        seed_session.execute(
            text(
                "SELECT column_name, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'media_file' AND column_name IN ('legal_hold', 'is_quarantined')"
            )
        ).all()
    )

    assert nullable == {"legal_hold": "NO", "is_quarantined": "NO"}
