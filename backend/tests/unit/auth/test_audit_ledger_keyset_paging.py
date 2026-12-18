"""The auth-config audit log and the erasure ledger page by keyset cursor: every row once.

Each test seeds 25 rows (the audit log filtered to its own key; the ledger dated ahead of every
real request, so its first three pages are the seeded rows), walks the service function with
``limit=10`` through ``fixtures.cursor_pages.walk_pages`` and asserts every row came back once in
newest-first order; the ``tied`` variant gives every row one timestamp so only ``id`` orders
them. Needs the migrated Postgres (pending the wave run). Red against the OFFSET functions.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.models.auth_config import AuthConfigAudit
from app.models.erasure import ErasureLedgerEntry
from app.services.auth.auth_config_service import AuthConfigService
from app.services.erasure_receipt import read_queries as erq
from tests.fixtures.cursor_pages import AHEAD
from tests.fixtures.cursor_pages import LIMIT
from tests.fixtures.cursor_pages import SEEDED
from tests.fixtures.cursor_pages import TIED
from tests.fixtures.cursor_pages import TIED_IDS
from tests.fixtures.cursor_pages import assert_exact
from tests.fixtures.cursor_pages import stamp
from tests.fixtures.cursor_pages import walk_pages

pytestmark = pytest.mark.unit


# --- the auth-config audit log -------------------------------------------------------------------


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_the_auth_config_audit_log_walks_every_entry_once_newest_first(db_session, tied):
    key = f"audit_paging_{uuid.uuid4().hex[:8]}"
    rows = []
    for n in range(SEEDED):
        row = AuthConfigAudit(
            config_key=key, change_type="update", new_value=str(n), created_at=stamp(n, tied)
        )
        db_session.add(row)
        rows.append(row)
    db_session.commit()

    def fetch(cursor):
        entries, nxt = AuthConfigService.get_audit_log(
            db_session, config_key=key, limit=LIMIT, cursor=cursor
        )
        return [e.id for e in entries], nxt

    pages, cursors = walk_pages(fetch)

    newest_first = sorted(rows, key=lambda r: (r.created_at, r.id), reverse=True)
    assert_exact(pages, cursors, [r.id for r in newest_first])


# --- the erasure ledger --------------------------------------------------------------------------


@pytest.mark.parametrize("tied", TIED, ids=TIED_IDS)
def test_the_erasure_ledger_walks_newest_request_first_from_a_window_that_is_all_ours(
    db_session, tied
):
    rows = []
    for n in range(SEEDED):
        row = ErasureLedgerEntry(
            subject_type="file",
            subject_file_uuid=uuid.uuid4(),
            status="complete",
            actor_kind="super_admin",
            sla_due_at=AHEAD + timedelta(days=30),
            requested_at=stamp(n, tied),
            counters={},
        )
        db_session.add(row)
        rows.append(row)
    db_session.commit()

    # These rows are dated ahead of every real request, so the first three pages are theirs.
    def fetch(cursor):
        entries, nxt, _latest = erq.list_ledger_page(
            db_session, status=None, cursor=cursor, limit=LIMIT
        )
        return [e.id for e in entries], nxt

    pages, _cursors = walk_pages(fetch, max_pages=3)

    newest_first = sorted(rows, key=lambda r: (r.requested_at, r.id), reverse=True)
    assert [i for page in pages for i in page][:SEEDED] == [r.id for r in newest_first]
