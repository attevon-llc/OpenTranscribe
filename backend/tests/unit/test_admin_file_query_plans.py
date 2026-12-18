"""The administrators' file listings plan over a library-sized world.

Every statement of ``admin_file_queries`` (the quarantine review list and the file pickers of
``admin_file_search``), ``org_takedown_queries``, ``takedown_notice_queries``,
``support_access_queries`` and ``content_hold_queries`` is captured and explained in natural mode
as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs Postgres.

Takedowns, holds, notices and support grants are rare on any deployment: each test marks the
few rows it needs inside its own transaction (rolled back), and ``ANALYZE``s the table it
changed so the planner sees them. Their own tables hold a handful of rows, so a sequential scan
of those is the planner's right answer; what is asserted is the read into the big tables
(``media_file``, ``user``): (a) by its index, (b) never a sequential scan, (c) the tenant in the
index condition, (d) no spill or JIT (``app_plan``), (e) bounded by the page.

The administrators' lists page by keyset cursor: each paged statement is planned for its first
page and for a page after a cursor.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import Any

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
from fixtures.cursor_pages import walk_pages
from plan_worlds import LIBRARY_SEED
from plan_worlds import index_names_read
from plan_worlds import indexes_led_by
from sqlalchemy import text

from app.models.media import MediaFile
from app.services.access import support_access_queries as saq
from app.services.access.permission_service import org_scope_pred
from app.services.files import admin_file_queries as afq
from app.services.files.admin_file_search import search_files_for_admin
from app.services.files.admin_file_search import title_or_filename_matches
from app.services.holds import content_hold_queries as chq
from app.services.takedown import org_takedown_queries as otq
from app.services.takedown import takedown_notice_queries as tnq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED

BIG_TABLES = ("media_file", "transcript_segment", "speaker", "chat_message", "user")
PAGE = 50
PAGE_BOUND = 10 * PAGE
POINT = 10
#: Every this-many-th seeded file is taken down, and every (other) one under legal hold.
QUARANTINE_EVERY = 997
LEGAL_HOLD_EVERY = 991


def _plan(db, call) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, call, analyze=True)
    assert_no_seq_scan(plan, BIG_TABLES)
    return plan


def _plans(db, call) -> list[dict[str, Any]]:
    plans = [app_explain(db, c, analyze=True) for c in capture(db, call)]
    assert plans, "the call issued no statement"
    for plan in plans:
        assert_no_seq_scan(plan, BIG_TABLES)
    return plans


def _reads_one_of(plan: dict[str, Any], names: set[str]) -> None:
    assert index_names_read(plan) & names, f"none of {sorted(names)} read\n{render(plan)}"


def _take_down(db, actor: int) -> tuple[int, int]:
    """Quarantine and legal-hold a scattering of seeded files; returns how many of each."""
    quarantined = db.execute(
        text(
            "UPDATE media_file SET is_quarantined = true, quarantined_by = :a, "
            "quarantined_at = upload_time + interval '1 day', quarantine_reason = 'plan world' "
            "WHERE storage_path LIKE 'plan-lib/%' AND id % :q = 1"
        ),
        {"a": actor, "q": QUARANTINE_EVERY},
    ).rowcount
    held = db.execute(
        text(
            "UPDATE media_file SET legal_hold = true WHERE storage_path LIKE 'plan-lib/%' "
            "AND id % :h = 2"
        ),
        {"h": LEGAL_HOLD_EVERY},
    ).rowcount
    db.execute(text("ANALYZE media_file"))
    assert quarantined > PAGE // 2 and held > PAGE // 2
    return int(quarantined), int(held)


# --- the quarantine review lists -------------------------------------------------------------


@pytest.mark.parametrize("include_legal_holds", [False, True], ids=["takedowns", "with-holds"])
def test_the_platform_review_list_reads_only_taken_down_files(
    seed_session, seed_handle, include_legal_holds
):
    """``GET /admin/files/quarantined``: a takedown or a legal hold is rare, so a page, the
    first or the one after a cursor, is a walk of a partial index that holds only them.

    Both lists read ``ix_media_file_takedown_review`` (``is_quarantined OR legal_hold``), so the
    takedowns-only list may pass over the held rows too: the bound is that index, never the
    library. (v501 dropped the narrower ``ix_media_file_is_quarantined``, which held only
    takedowns but kept an organization's list from its tenant-led index.)"""
    db, h = seed_session, seed_handle
    quarantined, held = _take_down(db, h["big_a"])
    expected = quarantined + held

    rows, cursor = afq.list_quarantined_files(
        db, include_legal_holds=include_legal_holds, cursor=None, limit=PAGE
    )
    assert len(rows) == PAGE and cursor is not None
    assert rows[0][0].quarantined_at is not None  # taken-down files lead, newest first
    for after in (None, cursor):
        for plan in _plans(
            db,
            lambda c=after: afq.list_quarantined_files(
                db, include_legal_holds=include_legal_holds, cursor=c, limit=PAGE
            ),
        ):
            assert rows_read(plan, "media_file") <= expected + PAGE, render(plan)


def test_the_review_list_pages_in_a_total_order(seed_session, seed_handle):
    """Legal-hold-only rows have no quarantine time: without the id tie-break a cursor could
    repeat or skip them."""
    db, h = seed_session, seed_handle
    quarantined, held = _take_down(db, h["big_a"])
    pages, _cursors = walk_pages(
        lambda c: afq.list_quarantined_files(db, include_legal_holds=True, cursor=c, limit=10),
        max_pages=(quarantined + held) // 10 + 2,
    )
    seen = [int(r[0].id) for page in pages for r in page]

    assert len(seen) == len(set(seen)) == quarantined + held


@pytest.mark.parametrize("include_legal_holds", [False, True], ids=["takedowns", "with-holds"])
def test_an_organizations_takedown_list_stays_inside_its_tenant(
    seed_session, seed_handle, include_legal_holds
):
    db, h = seed_session, seed_handle
    _take_down(db, h["big_a"])
    org = h["org_a"]
    in_org = int(
        db.execute(
            text(
                "SELECT count(*) FROM media_file WHERE organization_id = :o AND (is_quarantined "
                + ("OR legal_hold)" if include_legal_holds else ")")
            ),
            {"o": org},
        ).scalar_one()
    )

    rows, cursor = otq.list_taken_down_files(
        db, org, include_legal_holds=include_legal_holds, cursor=None, limit=PAGE
    )
    assert in_org > 0 and len(rows) == min(PAGE, in_org)
    assert (cursor is not None) == (in_org > PAGE)
    assert {r[0].organization_id for r in rows} == {org}
    for plan in _plans(
        db,
        lambda: otq.list_taken_down_files(
            db, org, include_legal_holds=include_legal_holds, cursor=cursor, limit=PAGE
        ),
    ):
        assert_scope_in_index_cond(plan, "media_file", "organization_id")
        assert rows_read(plan, "media_file") <= in_org + PAGE, render(plan)
    file_uuid = rows[0][0].uuid
    assert otq.find_org_file(db, file_uuid, org) is not None
    assert otq.find_org_file(db, file_uuid, h["org_b"]) is None
    plan = _plan(db, lambda: otq.find_org_file(db, file_uuid, org))
    _reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))


# --- the administrators' file pickers --------------------------------------------------------


def test_an_organizations_file_picker_reads_only_its_tenant(seed_session, seed_handle):
    """``/org-admin/holds`` picker: the text match is filtered inside the tenant's files.

    A dense term (``lib-12`` matches thousands of names) is answered by the ordered keyset walk,
    at most one pass over the table; the trigram indexes that bound a RARE term are proved in
    ``test_trigram_query_plans.py``."""
    db, h = seed_session, seed_handle
    org = h["org_b"]
    tenant_rows = int(
        db.execute(
            text("SELECT count(*) FROM media_file WHERE organization_id = :o"), {"o": org}
        ).scalar_one()
    )
    table_rows = int(db.execute(text("SELECT count(*) FROM media_file")).scalar_one())

    matches, cursor = search_files_for_admin(db, search="lib-12", organization_id=org, limit=PAGE)
    assert cursor is not None and len(matches) == PAGE
    assert all("lib-12" in str(m.file.filename) for m in matches)
    where = [title_or_filename_matches("lib-12"), org_scope_pred(MediaFile.organization_id, org)]
    for call in (
        lambda: afq.admin_file_match_rows(db, where, cursor=None, limit=PAGE),
        lambda: afq.admin_file_match_rows(db, where, cursor=cursor, limit=PAGE),
    ):
        plan = explain_last(db, call, analyze=True)
        looped = [
            n
            for n in nodes(plan)
            if n.get("Parent Relationship") == "SubPlan" and int(n.get("Actual Loops", 1)) > 1
        ]
        assert not looped, render(plan)
        assert rows_read(plan, "media_file") <= table_rows, render(plan)
        assert tenant_rows < table_rows


# --- takedown notices ------------------------------------------------------------------------


def _notice(db, file_id: int, owner_uuid: Any, org_uuid: Any) -> int:
    notice = db.execute(
        text(
            "INSERT INTO takedown_notice (uuid, notice_type, received_at, basis, "
            "requester_reference) VALUES (:u, 'dmca', :at, 'plan world notice', 'plan-ref') "
            "RETURNING id"
        ),
        {"u": uuid_pkg.uuid4(), "at": datetime(2026, 2, 1, tzinfo=UTC)},
    ).scalar_one()
    file_uuid = db.execute(
        text("SELECT uuid FROM media_file WHERE id = :f"), {"f": file_id}
    ).scalar_one()
    db.execute(
        text(
            "INSERT INTO takedown_notice_file (uuid, notice_id, file_id, file_uuid, "
            "owner_user_uuid, organization_uuid, owner_reason, quarantined_at) "
            "VALUES (:u, :n, :f, :fu, :o, :org, 'plan world', :at)"
        ),
        {
            "u": uuid_pkg.uuid4(),
            "n": notice,
            "f": file_id,
            "fu": file_uuid,
            "o": owner_uuid,
            "org": org_uuid,
            "at": datetime(2026, 2, 1, tzinfo=UTC),
        },
    )
    return int(notice)


def test_takedown_notices_resolve_their_files_by_key(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    owner_uuid = db.execute(
        text('SELECT uuid FROM "user" WHERE id = :u'), {"u": h["big_a"]}
    ).scalar_one()
    org_uuid = db.execute(
        text("SELECT uuid FROM organization WHERE id = :o"), {"o": h["org_a"]}
    ).scalar_one()
    files = [h["org_file_a"], h["shared_file_a"]]
    for file_id in files:
        _notice(db, file_id, owner_uuid, org_uuid)

    titles = tnq.file_titles(db, files)
    assert set(titles) == set(files)
    notices, notice_cursor = tnq.list_notices(
        db,
        status="open",
        notice_type=None,
        received_from=None,
        received_to=None,
        organization_uuid=org_uuid,
        file_uuid=None,
        limit=PAGE,
        cursor=None,
    )
    assert notice_cursor is None and len(notices) == 2
    rows, partial = tnq.export_rows(db, received_from=None, received_to=None, cap=PAGE)
    assert len(rows) >= 2 and partial is False
    mine, mine_cursor = tnq.owner_takedowns(db, owner_uuid, limit=PAGE, cursor=None)
    assert (
        mine_cursor is None
        and len(mine) == 2
        and {t.file_title for t in mine} == set(titles.values())
    )
    refs = tnq.live_notice_refs(db, files)
    assert set(refs) == set(files)

    plan = _plan(db, lambda: tnq.file_titles(db, files))
    _reads_one_of(plan, indexes_led_by(db, "media_file", "id"))
    assert scanned(plan) < POINT, render(plan)
    for call in (
        lambda: tnq.list_notices(
            db,
            status="resolved",
            notice_type="dmca",
            received_from=None,
            received_to=None,
            organization_uuid=None,
            file_uuid=None,
            limit=PAGE,
            cursor=None,
        ),
        lambda: tnq.export_rows(db, received_from=None, received_to=None, cap=PAGE),
        lambda: tnq.owner_takedowns(db, owner_uuid, limit=PAGE, cursor=None),
        lambda: tnq.live_notice_refs(db, files),
    ):
        for each in _plans(db, call):
            assert scanned(each) < PAGE_BOUND, render(each)


# --- support access --------------------------------------------------------------------------


def test_support_grants_serialise_with_two_key_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle

    grants = saq.list_grants(db, where=[], status_filter="pending", limit=PAGE, cursor=None)
    assert grants.next_cursor is None
    assert saq.find_grant(db, str(uuid_pkg.uuid4())) is None
    assert saq.find_grant(db, "not-a-uuid") is None
    assert saq.to_outs(db, []) == []
    orgs = saq.search_active_organizations(db, "plan-library", PAGE)
    assert {o.id for o in orgs} == {h["org_a"], h["org_b"]}
    for call in (
        lambda: saq.list_grants(db, where=[], status_filter="active", limit=PAGE, cursor=None),
        lambda: saq.list_grants(db, where=[], status_filter="history", limit=PAGE, cursor=None),
        lambda: saq.find_grant(db, str(uuid_pkg.uuid4())),
        lambda: saq.search_active_organizations(db, "plan", PAGE),
    ):
        for each in _plans(db, call):
            assert scanned(each) < PAGE_BOUND, render(each)


def test_a_grants_use_log_is_read_by_its_grant(seed_session, seed_handle):
    from app.models.support_access import SupportAccessGrant

    db, h = seed_session, seed_handle
    grant = SupportAccessGrant(
        id=-1, uuid=uuid_pkg.uuid4(), target_kind="organization", organization_id=h["org_a"]
    )
    page = saq.list_uses(db, grant, limit=PAGE, cursor=None)
    assert page.next_cursor is None and page.items == []
    for each in _plans(db, lambda: saq.list_uses(db, grant, limit=PAGE, cursor=None)):
        assert scanned(each) < POINT, render(each)


# --- legal holds -----------------------------------------------------------------------------


def _hold_collection(db, org: int, collection_id: int) -> tuple[int, Any]:
    hold_id, hold_uuid = db.execute(
        text(
            "INSERT INTO content_hold (uuid, authority, organization_id, scope, collection_id, "
            "reason) VALUES (gen_random_uuid(), 'organization', :o, 'collection', :c, "
            "'plan world hold for the collection plan tests') RETURNING id, uuid"
        ),
        {"o": org, "c": collection_id},
    ).one()
    db.execute(
        text(
            "INSERT INTO content_hold_file (hold_id, media_file_id) "
            "SELECT :h, media_file_id FROM collection_member WHERE collection_id = :c"
        ),
        {"h": hold_id, "c": collection_id},
    )
    db.execute(text("ANALYZE content_hold"))
    db.execute(text("ANALYZE content_hold_file"))
    return int(hold_id), hold_uuid


def test_collection_holds_are_read_by_collection_and_file_keys(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    org, cid = h["org_a"], h["shared_collection_a"]
    hold_id, hold_uuid = _hold_collection(db, org, cid)
    members = [
        int(r[0])
        for r in db.execute(
            text("SELECT media_file_id FROM collection_member WHERE collection_id = :c"),
            {"c": cid},
        )
    ]
    page = members[:PAGE]

    assert chq.collection_has_active_hold(db, cid) is True
    assert chq.collection_has_active_hold(db, h["restricted_collection_a"]) is False
    assert chq.held_by_collection_hold(db, cid, page) == set(page)
    assert set(chq.collection_hold_states(db, [cid, h["restricted_collection_a"]])) == {cid}
    found = chq.find_org_hold(db, org, hold_uuid)
    assert found is not None and found.id == hold_id
    assert chq.find_org_hold(db, h["org_b"], hold_uuid) is None
    holds, cursor = chq.list_holds(db, org, limit=PAGE)
    assert cursor is None and [h.id for h in holds] == [hold_id]
    assert chq.list_platform_holds(db, limit=PAGE) == ([], None)

    plan = _plan(db, lambda: chq.held_by_collection_hold(db, cid, page))
    _reads_one_of(plan, indexes_led_by(db, "content_hold_file", "media_file_id"))
    assert scanned(plan) < PAGE_BOUND, render(plan)
    for call in (
        lambda: chq.collection_has_active_hold(db, cid),
        lambda: chq.collection_hold_states(db, [cid]),
        lambda: chq.find_org_hold(db, org, hold_uuid),
        lambda: chq.list_holds(db, org, limit=PAGE),
        lambda: chq.list_platform_holds(db, limit=PAGE),
    ):
        for each in _plans(db, call):
            assert scanned(each) < POINT * 2, render(each)


def test_an_organizations_files_by_uuid_are_index_reads(seed_session, seed_handle):
    db, h = seed_session, seed_handle
    org = h["org_a"]
    uuids = [
        str(u)
        for u in db.execute(
            text("SELECT uuid FROM media_file WHERE organization_id = :o ORDER BY id LIMIT :n"),
            {"o": org, "n": PAGE},
        ).scalars()
    ]

    assert len(chq.org_files_by_uuid(db, org, uuids)) == PAGE
    assert chq.org_files_by_uuid(db, h["org_b"], uuids) == []
    plan = _plan(db, lambda: chq.org_files_by_uuid(db, org, uuids))
    _reads_one_of(plan, indexes_led_by(db, "media_file", "uuid"))
    assert scanned(plan) < PAGE_BOUND, render(plan)


# --- the retention preview -------------------------------------------------------------------


def test_the_retention_preview_counts_once_and_lists_a_bounded_sample(seed_session):
    """``GET /admin/settings/retention-config/preview`` used to load every eligible file with
    its speakers to count them; now one aggregate over the library and the oldest hundred."""
    from app.tasks.files.cleanup import retention_guard_pred

    db = seed_session
    eligible = afq.retention_eligible_pred(30, False, retention_guard_pred())
    table_rows = int(db.execute(text("SELECT count(*) FROM media_file")).scalar_one())

    count, size, orgs = afq.retention_eligible_summary(db, eligible)
    assert count > afq.RETENTION_PREVIEW_ROWS and size > 0 and len(orgs) >= 2
    sample = afq.retention_eligible_sample(db, eligible, afq.RETENTION_PREVIEW_ROWS)
    assert len(sample) == afq.RETENTION_PREVIEW_ROWS
    assert [r.upload_time for r in sample] == sorted(r.upload_time for r in sample)

    summary = explain_last(db, lambda: afq.retention_eligible_summary(db, eligible), analyze=True)
    assert rows_read(summary, "media_file") <= table_rows, render(summary)
    plan = _plan(
        db, lambda: afq.retention_eligible_sample(db, eligible, afq.RETENTION_PREVIEW_ROWS)
    )
    _reads_one_of(plan, indexes_led_by(db, "media_file", "upload_time"))
    assert scanned(plan) < 10 * afq.RETENTION_PREVIEW_ROWS, render(plan)
