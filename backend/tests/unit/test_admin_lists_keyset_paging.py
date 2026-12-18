"""The administrators' lists page by keyset cursor: every row once, ties broken by id.

Each family seeds 25 rows, walks the service function with ``limit=10`` through
``fixtures.cursor_pages.walk_pages`` and asserts the three pages hold every row exactly once in
the list's order; a second test pins rows that tie on every sort key apart by ``id``. Needs the
migrated Postgres (pending the wave run). Against the OFFSET functions these were red: the
functions took ``offset``, not ``cursor``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.core.tenancy import UNSCOPED
from app.db.keyset import InvalidCursorError
from app.models.content_hold import AUTHORITY_ORGANIZATION
from app.models.content_hold import ContentHold
from app.services.files import admin_file_queries as afq
from app.services.files.admin_file_search import search_files_for_admin
from app.services.holds import content_hold_queries as chq
from app.services.takedown import org_takedown_queries as otq
from tests.fixtures.cursor_pages import walk_pages
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

SEEDED = 25
LIMIT = 10
STAMP = datetime(2026, 11, 1, tzinfo=UTC)


def assert_walk_is_exact(pages: list[list], cursors: list[str | None], expected: list[int]) -> None:
    """Three pages of 10, 10 and 5; every expected id once, in order; the last cursor is None."""
    assert [len(p) for p in pages] == [LIMIT, LIMIT, SEEDED - 2 * LIMIT]
    assert [c is None for c in cursors] == [False, False, True]
    assert [row_id(r) for page in pages for r in page] == expected


def row_id(row) -> int:
    """The leading entity's id: a result ``Row`` is a ``Sequence``, not a ``tuple``."""
    return int(row[0].id if isinstance(row, Sequence) else row.id)


# --- the takedown review queues -------------------------------------------------------------


def _take_down(db, owner, org_id, *, at: datetime | None) -> int:
    row = make_file(db, owner, org_id)
    row.is_quarantined = True
    row.quarantined_at = at
    db.commit()
    return int(row.id)


def _seed_takedowns(db, org_id: int | None, owner, *, tied: bool) -> list[int]:
    """25 takedowns, newest first in the returned ids; every fifth has no takedown time."""
    ids = []
    for n in range(SEEDED):
        at = None if n % 5 == 0 else STAMP if tied else STAMP + timedelta(minutes=n)
        ids.append(_take_down(db, owner, org_id, at=at))
    return ids


def _review_order(db, ids: list[int]) -> list[int]:
    """The queue's order: takedown time newest first, NULLs after, then id newest first."""
    from app.models.media import MediaFile

    rows = db.query(MediaFile.id, MediaFile.quarantined_at).filter(MediaFile.id.in_(ids)).all()
    stamped = sorted(
        (r for r in rows if r[1] is not None), key=lambda r: (r[1], r[0]), reverse=True
    )
    unstamped = sorted((r for r in rows if r[1] is None), key=lambda r: r[0], reverse=True)
    return [int(r[0]) for r in stamped + unstamped]


@pytest.mark.parametrize("tied", [False, True], ids=["distinct", "tied-on-time"])
def test_the_platform_review_queue_walks_every_takedown_once(db_session, tied):
    owner = make_user(db_session, "owner")
    ids = _seed_takedowns(db_session, None, owner, tied=tied)

    def fetch(cursor):
        rows, nxt = afq.list_quarantined_files(
            db_session, include_legal_holds=False, cursor=cursor, limit=LIMIT
        )
        return [r for r in rows if int(r[0].id) in ids], nxt

    # Other takedowns in a shared database would shorten a page: assert on the order, not sizes.
    pages, cursors = walk_pages(fetch)
    seen = [row_id(r) for page in pages for r in page]
    assert seen == _review_order(db_session, ids)
    assert cursors[-1] is None


@pytest.mark.parametrize("tied", [False, True], ids=["distinct", "tied-on-time"])
def test_an_organizations_review_queue_walks_every_takedown_once(db_session, tied):
    org, other = make_org(db_session, "a"), make_org(db_session, "b")
    owner = make_user(db_session, "owner")
    ids = _seed_takedowns(db_session, org.id, owner, tied=tied)
    _take_down(db_session, owner, other.id, at=STAMP)

    pages, cursors = walk_pages(
        lambda cursor: otq.list_taken_down_files(
            db_session, org.id, include_legal_holds=False, cursor=cursor, limit=LIMIT
        )
    )

    assert_walk_is_exact(pages, cursors, _review_order(db_session, ids))


def test_a_review_queue_cursor_from_another_list_is_refused(db_session):
    from app.db.keyset import encode_cursor

    with pytest.raises(InvalidCursorError):
        afq.list_quarantined_files(
            db_session, include_legal_holds=False, cursor=encode_cursor([1]), limit=LIMIT
        )


# --- the file pickers -----------------------------------------------------------------------


@pytest.mark.parametrize("tied", [False, True], ids=["distinct", "tied-on-time"])
def test_the_file_picker_walks_every_match_once(db_session, tied):
    owner = make_user(db_session, "owner")
    needle = f"pickerneedle{make_user(db_session, 'x').id}"
    expected = []
    for n in range(SEEDED):
        row = make_file(db_session, owner)
        row.title = f"{needle} {n}"
        row.upload_time = STAMP if tied else STAMP + timedelta(minutes=n)
        expected.append(row)
    db_session.commit()

    pages, cursors = walk_pages(
        lambda cursor: search_files_for_admin(
            db_session, search=needle, organization_id=UNSCOPED, limit=LIMIT, cursor=cursor
        )
    )

    assert [len(p) for p in pages] == [LIMIT, LIMIT, SEEDED - 2 * LIMIT]
    assert cursors[-1] is None
    newest_first = sorted(expected, key=lambda r: (r.upload_time, r.id), reverse=True)
    assert [m.file.id for page in pages for m in page] == [r.id for r in newest_first]


def test_a_picker_cursor_from_another_list_is_refused(db_session):
    from app.db.keyset import encode_cursor

    with pytest.raises(InvalidCursorError):
        search_files_for_admin(
            db_session, search="x", organization_id=UNSCOPED, limit=LIMIT, cursor=encode_cursor([1])
        )


# --- legal holds ----------------------------------------------------------------------------


def test_an_organizations_holds_walk_newest_first_with_every_hold_once(db_session):
    org, other = make_org(db_session, "a"), make_org(db_session, "b")
    ids = []
    for _ in range(SEEDED):
        hold = ContentHold(
            organization_id=org.id,
            authority=AUTHORITY_ORGANIZATION,
            scope="file",
            reason="pending litigation matter",
        )
        db_session.add(hold)
        db_session.flush()
        ids.append(int(hold.id))
    db_session.add(
        ContentHold(
            organization_id=other.id,
            authority=AUTHORITY_ORGANIZATION,
            scope="file",
            reason="another organization",
        )
    )
    db_session.commit()

    pages, cursors = walk_pages(
        lambda cursor: chq.list_holds(db_session, org.id, limit=LIMIT, cursor=cursor)
    )

    assert [len(p) for p in pages] == [LIMIT, LIMIT, SEEDED - 2 * LIMIT]
    assert cursors[-1] is None
    assert [int(h.id) for page in pages for h in page] == sorted(ids, reverse=True)
