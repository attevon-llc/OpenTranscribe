"""Takedown notices and an owner's takedowns page by keyset cursor: every row once, ties by id.

Each test seeds 25 rows, walks the service function with ``limit=10`` through
``fixtures.cursor_pages.walk_pages`` and asserts the three pages hold every row exactly once in
the list's order; the ``tied`` variant gives every row one timestamp so only ``id`` orders them.
Needs the migrated Postgres (pending the wave run). Red against the OFFSET functions: they took
``offset``, not ``cursor``.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.models.takedown import TakedownNotice
from app.models.takedown import TakedownNoticeFile
from app.services.takedown import takedown_notice_queries as tnq
from tests.fixtures.cursor_pages import AHEAD
from tests.fixtures.cursor_pages import LIMIT
from tests.fixtures.cursor_pages import SEEDED
from tests.fixtures.cursor_pages import TIED
from tests.fixtures.cursor_pages import TIED_IDS
from tests.fixtures.cursor_pages import assert_exact
from tests.fixtures.cursor_pages import stamp
from tests.fixtures.cursor_pages import walk_pages

pytestmark = pytest.mark.unit


# --- takedown notices ----------------------------------------------------------------------------


def _notice(db, n: int, tied: bool, **fields) -> TakedownNotice:
    # A notice from a requester carries their reference: only an operator action has none
    # (``ck_takedown_notice_operator_action_has_no_requester``).
    row = TakedownNotice(
        notice_type="dmca",
        received_at=stamp(n, tied),
        requester_reference=f"paging-test-{n}",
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
