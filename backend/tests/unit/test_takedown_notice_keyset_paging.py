"""Takedown notices and an owner's takedowns page by keyset cursor: every row once, ties by id.

Each test seeds 25 rows, walks the service function with ``limit=10`` through
``fixtures.cursor_pages.walk_pages`` and asserts the three pages hold every row exactly once in
the list's order; the ``tied`` variant gives every row one timestamp so only ``id`` orders them.
Needs the migrated Postgres (pending the wave run). Red against the OFFSET functions: they took
``offset``, not ``cursor``.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest

from app.models.takedown import TakedownNotice
from app.models.takedown import TakedownNoticeFile
from app.services import takedown_notice_queries as tnq
from tests.fixtures.cursor_pages import walk_pages

pytestmark = pytest.mark.unit

SEEDED = 25
LIMIT = 10
SIZES = [LIMIT, LIMIT, SEEDED - 2 * LIMIT]
#: Far enough ahead that these rows lead every newest-first list of a used database.
AHEAD = datetime.now(UTC) + timedelta(days=3650)
TIED = [False, True]
TIED_IDS = ["distinct", "tied"]


def stamp(n: int, tied: bool) -> datetime:
    return AHEAD if tied else AHEAD + timedelta(minutes=n)


def assert_exact(pages: list[list], cursors: list[str | None], expected: list) -> None:
    """Pages of 10, 10 and 5; the last cursor is None; the flattened ids equal ``expected``."""
    assert [len(p) for p in pages] == SIZES
    assert [c is None for c in cursors] == [False, False, True]
    assert [x for page in pages for x in page] == expected


# --- takedown notices ----------------------------------------------------------------------------


def _notice(db, n: int, tied: bool, **fields) -> TakedownNotice:
    row = TakedownNotice(
        notice_type="dmca",
        received_at=stamp(n, tied),
        basis="paging test notice",
        **fields,
    )
    db.add(row)
    db.flush()
    return row


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_takedown_notices_walk_every_notice_once_newest_received_first(db_session, tied):
    rows = [_notice(db_session, n, tied) for n in range(SEEDED)]
    db_session.commit()

    def fetch(cursor):
        notices, nxt = tnq.list_notices(
            db_session,
            status=None,
            notice_type=None,
            received_from=AHEAD - timedelta(days=1),
            received_to=None,
            organization_uuid=None,
            file_uuid=None,
            limit=LIMIT,
            cursor=cursor,
        )
        return [n.id for n in notices], nxt

    pages, cursors = walk_pages(fetch)

    newest_first = sorted(rows, key=lambda r: (r.received_at, r.id), reverse=True)
    assert_exact(pages, cursors, [r.id for r in newest_first])


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_an_owners_takedowns_walk_every_takedown_once_newest_first(db_session, tied):
    owner = uuid.uuid4()
    notice = _notice(db_session, 0, False)
    links = []
    for n in range(SEEDED):
        link = TakedownNoticeFile(
            notice_id=notice.id,
            file_uuid=uuid.uuid4(),
            owner_user_uuid=owner,
            owner_reason="paging test",
            quarantined_at=stamp(n, tied),
        )
        db_session.add(link)
        links.append(link)
    db_session.add(
        TakedownNoticeFile(
            notice_id=notice.id,
            file_uuid=uuid.uuid4(),
            owner_user_uuid=uuid.uuid4(),
            owner_reason="somebody else's",
            quarantined_at=AHEAD,
        )
    )
    db_session.commit()

    def fetch(cursor):
        takedowns, nxt = tnq.owner_takedowns(db_session, owner, limit=LIMIT, cursor=cursor)
        return [t.link_uuid for t in takedowns], nxt

    pages, cursors = walk_pages(fetch)

    newest_first = sorted(links, key=lambda r: (r.quarantined_at, r.id), reverse=True)
    assert_exact(pages, cursors, [str(r.uuid) for r in newest_first])
