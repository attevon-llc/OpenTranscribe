"""``GET /legal/acknowledgments`` pages by keyset cursor: every acceptance once, newest first.

Seeds 25 acceptances (dated ahead of every real one, so the first three pages of the
instance-wide list are ours, or in their own organization, so the scoped list is exactly
ours), walks ``list_acceptances_with_email`` with ``limit=10`` through
``fixtures.cursor_pages.walk_pages``, and checks the order across pages. The ``tied`` variant
gives every row one timestamp so only ``id`` orders them. Needs the migrated Postgres (pending
the wave run). Red against the unbounded list, which returned every row in one response.
"""

from __future__ import annotations

import uuid

import pytest

from app.db.keyset import InvalidCursorError
from app.legal import acceptance_queries
from app.models.legal_acceptance import LegalAcceptance
from tests.fixtures.cursor_pages import LIMIT
from tests.fixtures.cursor_pages import SEEDED
from tests.fixtures.cursor_pages import TIED
from tests.fixtures.cursor_pages import TIED_IDS
from tests.fixtures.cursor_pages import assert_exact
from tests.fixtures.cursor_pages import stamp
from tests.fixtures.cursor_pages import walk_pages
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _seed(db, tied: bool):
    org = make_org(db, "acc_page")
    user = make_user(db, "acc_page")
    rows = []
    for n in range(SEEDED):
        row = LegalAcceptance(
            user_id=user.id,
            document_key="paging-doc",
            version="1",
            sha256=uuid.uuid4().hex * 2,
            accepted_at=stamp(n, tied),
            organization_id=org.id,
            organization_uuid=org.uuid,
        )
        db.add(row)
        rows.append(row)
    db.commit()
    return org, user, sorted(rows, key=lambda r: (r.accepted_at, r.id), reverse=True)


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_an_organizations_acceptances_walk_every_row_once_newest_first(db_session, tied):
    org, user, newest_first = _seed(db_session, tied)

    def fetch(cursor):
        rows, nxt = acceptance_queries.list_acceptances_with_email(
            db_session, org.id, cursor=cursor, limit=LIMIT
        )
        assert {email for _, email in rows} == {user.email}
        return [r.id for r, _ in rows], nxt

    pages, cursors = walk_pages(fetch)

    assert_exact(pages, cursors, [r.id for r in newest_first])


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_the_instance_wide_list_leads_with_the_newest_rows_and_pages_on(db_session, tied):
    _, _, newest_first = _seed(db_session, tied)

    def fetch(cursor):
        rows, nxt = acceptance_queries.list_acceptances_with_email(
            db_session, cursor=cursor, limit=LIMIT
        )
        return [r.id for r, _ in rows], nxt

    pages, _ = walk_pages(fetch, max_pages=3)

    assert [i for page in pages for i in page][:SEEDED] == [r.id for r in newest_first]


def test_a_foreign_cursor_is_refused(db_session):
    with pytest.raises(InvalidCursorError):
        acceptance_queries.list_acceptances_with_email(
            db_session, cursor="not-a-cursor", limit=LIMIT
        )
