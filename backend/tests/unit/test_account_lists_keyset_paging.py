"""The account lists and the approval queue page by keyset cursor: every row once, ties by id.

Each test seeds 25 accounts, walks the service function with ``limit=10`` through
``fixtures.cursor_pages.walk_pages`` (the whole-table lists from a cursor that starts just before
the seeded rows) and asserts each account came back exactly once, in the list's order; the
``tied`` variant gives every account one name so only ``id`` orders them. Needs the migrated
Postgres (pending the wave run). Red against the OFFSET functions: they took ``offset``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from datetime import timedelta

import pytest

from app.db.keyset import encode_cursor
from app.models.user import User
from app.services.accounts import user_queries as uq
from tests.fixtures.cursor_pages import LIMIT
from tests.fixtures.cursor_pages import SEEDED
from tests.fixtures.cursor_pages import TIED
from tests.fixtures.cursor_pages import TIED_IDS
from tests.fixtures.cursor_pages import assert_exact
from tests.fixtures.cursor_pages import walk_pages
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


# --- accounts ------------------------------------------------------------------------------------


def _users(db, prefix: str, tied: bool) -> list[User]:
    users = []
    for n in range(SEEDED):
        user = make_user(db, f"{prefix}{n:02d}")
        user.full_name = f"{prefix} same" if tied else f"{prefix} {n:02d}"
        users.append(user)
    db.commit()
    return users


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_the_admin_search_walks_every_matching_account_once_by_id(db_session, tied):
    prefix = f"pg{uuid.uuid4().hex[:8]}"
    users = _users(db_session, prefix, tied)

    def fetch(cursor):
        accounts, nxt = uq.search_users_paginated(
            db_session,
            text_query=prefix,
            role=None,
            auth_type=None,
            is_active=None,
            cursor=cursor,
            limit=LIMIT,
        )
        return [u.id for u in accounts], nxt

    pages, cursors = walk_pages(fetch)

    assert_exact(pages, cursors, sorted(u.id for u in users))


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_the_name_ordered_account_list_pages_by_lowercase_name_then_id(db_session, tied):
    prefix = f"zzpg{uuid.uuid4().hex[:8]}"
    users = _users(db_session, prefix, tied)
    # Start just before this prefix's names: the accounts after it are these 25 and the
    # accounts with no name at all, which sort last.
    start = encode_cursor([prefix.lower(), 0])
    mine = {u.id for u in users}

    pages, _cursors = walk_pages(
        lambda cursor: uq.list_users_by_name(db_session, cursor or start, LIMIT), max_pages=500
    )
    seen = [u.id for page in pages for u in page]

    assert len(seen) == len(set(seen)), "an account came back on two pages"
    ours = [i for i in seen if i in mine]
    assert ours == [u.id for u in sorted(users, key=lambda u: ((u.full_name or "").lower(), u.id))]


def test_the_id_ordered_account_list_continues_after_its_cursor(db_session):
    prefix = f"pg{uuid.uuid4().hex[:8]}"
    users = _users(db_session, prefix, False)
    start = encode_cursor([min(u.id for u in users) - 1])
    mine = {u.id for u in users}

    pages, _cursors = walk_pages(
        lambda cursor: uq.list_users_by_id(db_session, cursor or start, LIMIT), max_pages=500
    )
    seen = [u.id for page in pages for u in page]

    assert len(seen) == len(set(seen))
    assert [i for i in seen if i in mine] == sorted(mine)


def test_the_approval_queue_walks_oldest_first(db_session):
    prefix = f"pg{uuid.uuid4().hex[:8]}"
    users = _users(db_session, prefix, False)
    base = datetime(2090, 1, 1)
    for n, user in enumerate(users):
        user.approval_status = "pending"
        user.created_at = base + timedelta(minutes=n)
    db_session.commit()
    # The queue is oldest first, so these 2090 rows are its tail: start just before them.
    start = encode_cursor([base - timedelta(days=1), 0])

    def fetch(cursor):
        accounts, nxt = uq.list_users_by_approval_status(
            db_session, "pending", cursor or start, LIMIT
        )
        return [u.id for u in accounts], nxt

    pages, cursors = walk_pages(fetch)

    assert_exact(pages, cursors, [u.id for u in users])
