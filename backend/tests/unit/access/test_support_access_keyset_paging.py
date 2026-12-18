"""Support-access grants and their use log page by keyset cursor: every row once, ties by id.

Each test seeds 25 rows, walks the service function with ``limit=10`` through
``fixtures.cursor_pages.walk_pages`` and asserts the three pages hold every row exactly once in
the list's order; the ``tied`` variant gives every row one timestamp so only ``id`` orders them.
Needs the migrated Postgres (pending the wave run). Red against the OFFSET functions: they took
``offset``, not ``cursor``.
"""

from __future__ import annotations

import pytest

from app.db.keyset import InvalidCursorError
from app.db.keyset import encode_cursor
from app.models.support_access import SupportAccessGrant
from app.models.support_access import SupportAccessUse
from app.services.access import support_access_queries as saq
from tests.fixtures.cursor_pages import LIMIT
from tests.fixtures.cursor_pages import SEEDED
from tests.fixtures.cursor_pages import TIED
from tests.fixtures.cursor_pages import TIED_IDS
from tests.fixtures.cursor_pages import assert_exact
from tests.fixtures.cursor_pages import stamp
from tests.fixtures.cursor_pages import walk_pages
from tests.fixtures.tag_world import make_org

pytestmark = pytest.mark.unit


# --- support access ------------------------------------------------------------------------------


def _grant(db, org_id: int, n: int, tied: bool, decision: str | None = None) -> SupportAccessGrant:
    row = SupportAccessGrant(
        target_kind="organization",
        organization_id=org_id,
        access_level="read",
        grant_mode="approved",
        reason="paging test, a reason of ten characters or more",
        requested_duration_minutes=60,
        requested_at=stamp(n, tied),
        decision=decision,
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_support_grants_walk_every_grant_once_newest_request_first(db_session, tied):
    org, other = make_org(db_session, "a"), make_org(db_session, "b")
    rows = [_grant(db_session, org.id, n, tied) for n in range(SEEDED)]
    _grant(db_session, other.id, 99, tied)
    db_session.commit()

    def fetch(cursor):
        page = saq.list_grants(
            db_session,
            where=[SupportAccessGrant.organization_id == org.id],
            status_filter=None,
            limit=LIMIT,
            cursor=cursor,
        )
        return [g.uuid for g in page.items], page.next_cursor

    pages, cursors = walk_pages(fetch)

    newest_first = sorted(rows, key=lambda r: (r.requested_at, r.id), reverse=True)
    assert_exact(pages, cursors, [str(r.uuid) for r in newest_first])


def test_the_history_filter_pages_past_newer_pending_requests(db_session):
    """Wave Dec-13: the History list filtered pending out in the client, so 60 newer pending
    requests filled whole pages and the panel showed "No past requests." beside a Load more
    that added nothing. ``status=history`` filters in SQL: every page is decided rows only."""
    org = make_org(db_session, "h")
    decided = [_grant(db_session, org.id, n, False, decision="denied") for n in range(SEEDED)]
    for n in range(3 * LIMIT):
        _grant(db_session, org.id, 1000 + n, False)
    db_session.commit()

    def fetch(cursor):
        page = saq.list_grants(
            db_session,
            where=[SupportAccessGrant.organization_id == org.id],
            status_filter="history",
            limit=LIMIT,
            cursor=cursor,
        )
        return [g.uuid for g in page.items], page.next_cursor

    pages, cursors = walk_pages(fetch)

    newest_first = sorted(decided, key=lambda r: (r.requested_at, r.id), reverse=True)
    assert_exact(pages, cursors, [str(r.uuid) for r in newest_first])


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_a_grants_use_log_walks_every_use_once_newest_first(db_session, tied):
    org = make_org(db_session, "a")
    grant = _grant(db_session, org.id, 0, False)
    for n in range(SEEDED):
        db_session.add(
            SupportAccessUse(
                grant_id=grant.id,
                occurred_at=stamp(n, tied),
                method="GET",
                route=f"/api/use/{n:02d}",
            )
        )
    db_session.commit()

    pages, cursors = walk_pages(
        lambda cursor: (lambda p: ([u.route for u in p.items], p.next_cursor))(
            saq.list_uses(db_session, grant, limit=LIMIT, cursor=cursor)
        )
    )

    # Inserted in route order, so ids (and, distinct, the times) rise with it: newest first
    # is the reverse, and a tie falls back to the id.
    assert_exact(pages, cursors, [f"/api/use/{n:02d}" for n in reversed(range(SEEDED))])


def test_a_support_cursor_from_another_list_is_refused(db_session):
    with pytest.raises(InvalidCursorError):
        saq.list_grants(
            db_session, where=[], status_filter=None, limit=LIMIT, cursor=encode_cursor([1])
        )
