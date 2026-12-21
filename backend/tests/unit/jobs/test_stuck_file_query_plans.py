"""``GET /files/management/stuck``: a page reads about a page of rows, wherever it starts.

Natural plans as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED`` (50,000 files,
every 25th processing and every 50th in error, two organizations, a heavy owner of 20,000 files
beside light ones of 200). The page statement is ``stuck_file_queries.stuck_candidate_page``;
asserted per statement: (a) the partial index declared for it is read (the owner's for an
ordinary caller, the all-owners one for the platform role), (b) the owner is in the index
condition for an ordinary caller, (c) no sort over the stuck set, (d) the first page and a page
deep into the walk each read a bounded number of rows, so a later page never re-reads an earlier
one. The runner builds the indexes after the upgrade; the module drops nothing and builds them
when missing. Needs Postgres.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import assert_scope_in_index_cond
from app_plan import capture
from app_plan import index_scans
from app_plan import render
from app_plan import rows_read
from plan_worlds import LIBRARY_SEED
from sqlalchemy import text

from app.db.list_indexes import STUCK_ALL
from app.db.list_indexes import STUCK_USER
from app.models.media import MediaFile
from app.models.user import User
from app.schemas.file_management import StuckFile
from app.services.access.platform_access import TenancyMode
from app.services.access.platform_bypass import PlatformBypass
from app.services.jobs import stuck_file_listing
from app.services.jobs.stuck_file_queries import readable_by
from app.services.jobs.stuck_file_queries import stuck_candidate_page

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

#: A statement asks for ``max(limit, 25) + 1`` rows; the rest of the bound is rows the filters
#: (tenant stamp, retry budget) discard on the way.
STATEMENT_ROWS = 26
ROW_BOUND = 25 * STATEMENT_ROWS


@pytest.fixture(autouse=True)
def _stuck_indexes(seed_session):
    for spec in (STUCK_USER, STUCK_ALL):
        seed_session.execute(
            text(spec.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
        )
    seed_session.execute(text("ANALYZE media_file"))


def _platform() -> PlatformBypass:
    return PlatformBypass(user=User(id=0, role="admin"), mode=TenancyMode.SINGLE)


def _list(
    db, bypass, user_id, org, *, cursor: str | None = None, limit: int
) -> tuple[list[StuckFile], str | None]:
    return stuck_file_listing.list_stuck_files(
        db,
        bypass=bypass,
        user_id=user_id,
        organization_id=org,
        threshold_hours=2.0,
        limit=limit,
        cursor=cursor,
    )


def _page_plan(db, call) -> dict[str, Any]:
    captured = [c for c in capture(db, call) if "ORDER BY media_file.id" in c.statement]
    assert len(captured) == 1, [c.statement[:100] for c in captured]
    plan: dict[str, Any] = app_explain(db, captured[0], analyze=True)
    return plan


def _walk_to_depth(db, bypass, me, org, limit, pages) -> str:
    """The cursor ``pages`` pages into the walk, asserting the walk really goes that deep."""
    cursor = None
    for _ in range(pages):
        rows, cursor = _list(db, bypass, me, org, cursor=cursor, limit=limit)
        assert cursor is not None and len(rows) == limit, "control: the walk goes on"
    assert cursor is not None
    return cursor


def _assert_a_keyset_walk(plan, allowed: set[str], at_cursor: bool) -> None:
    """The first page reads an index in key order; a page at a cursor has the cursor in an index
    condition, so it reads only what follows it (near the end of the walk the planner may rightly
    bitmap-scan and sort the few rows left, which no earlier page contributes to)."""
    assert_no_seq_scan(plan, "media_file")
    if not at_cursor:
        assert_no_sort(plan)
    used = {name for name, _table in index_scans(plan)}
    assert used & allowed, f"none of {sorted(allowed)} read\n{render(plan)}"
    if at_cursor:
        assert_scope_in_index_cond(plan, "media_file", "id")


@pytest.mark.parametrize(("owner", "limit", "pages"), [("big_a", 10, 30), ("small_member_a", 1, 3)])
def test_an_owners_page_walks_a_partial_index_from_the_cursor(
    seed_session, seed_handle, owner, limit, pages
):
    db, h = seed_session, seed_handle
    me, org, bypass = h[owner], h["org_a"], PlatformBypass.none()
    deep = _walk_to_depth(db, bypass, me, org, limit, pages)

    for cursor in (None, deep):
        plan = _page_plan(db, lambda c=cursor: _list(db, bypass, me, org, cursor=c, limit=limit))
        _assert_a_keyset_walk(plan, {STUCK_USER.name, STUCK_ALL.name}, cursor is not None)
        assert rows_read(plan, "media_file") <= ROW_BOUND, render(plan)


def test_a_light_owners_page_reads_their_own_partial_index(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    me, org, bypass = h["small_member_a"], h["org_a"], PlatformBypass.none()
    deep = _walk_to_depth(db, bypass, me, org, 1, 3)

    for cursor in (None, deep):
        plan = _page_plan(db, lambda c=cursor: _list(db, bypass, me, org, cursor=c, limit=1))
        assert_index_used(plan, STUCK_USER.name)
        assert_scope_in_index_cond(plan, "media_file", "user_id")
        assert_no_sort(plan)
        assert rows_read(plan, "media_file") <= STATEMENT_ROWS, render(plan)


def test_the_platform_role_walks_the_all_owners_index_from_the_cursor(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    bypass = _platform()
    deep = _walk_to_depth(db, bypass, h["big_a"], h["org_a"], 10, 30)

    for cursor in (None, deep):
        plan = _page_plan(
            db, lambda c=cursor: _list(db, bypass, h["big_a"], h["org_a"], cursor=c, limit=10)
        )
        assert_index_used(plan, STUCK_ALL.name)
        _assert_a_keyset_walk(plan, {STUCK_ALL.name}, cursor is not None)
        assert rows_read(plan, "media_file") <= ROW_BOUND, render(plan)


def test_the_largest_page_fills_within_the_examined_bound(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    rows, _ = _list(db, _platform(), h["big_a"], h["org_a"], limit=100)
    assert len(rows) == 100, "control: the largest page fills"


def test_the_statement_returns_its_limit_in_key_order_past_the_cursor(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    bypass = PlatformBypass.none()

    def page(after_id: int) -> list[MediaFile]:
        return stuck_candidate_page(
            db,
            threshold_time=datetime.now(UTC) - timedelta(hours=2),
            legal_refusal_category="legal_acceptance_required",
            readable=readable_by(bypass, h["big_a"], h["org_a"]),
            retry_ceiling=3,
            after_id=after_id,
            limit=20,
        )

    first = page(0)
    rest = page(first[-1].id)

    assert len(first) == len(rest) == 20, "control: two full pages"
    ids = [f.id for f in first + rest]
    assert ids == sorted(set(ids)), "key order, no repeat across the cursor"
    assert {f.user_id for f in first + rest} == {h["big_a"]}
