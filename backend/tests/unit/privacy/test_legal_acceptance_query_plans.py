"""``GET /legal/acknowledgments``: a page reads one page of index rows, at any table size.

The list used to load every acceptance (a row per account per document, growing with the
instance). Over 8,000 acceptances in two organizations, natural plans as the request role
(``app_plan``): (a) the instance-wide page reads ``ix_legal_acceptance_accepted_at_id`` backward
with no sort, (b) an organization's page reads ``ix_legal_acceptance_org_accepted_at_id`` with
the organization in the index condition, (c) a later page starts at the cursor instead of
filtering what came before, (d) a page costs the same statements at two sizes. The runner builds
both indexes after the upgrade, so the recipe creates the same definitions when the template
lacks them. Needs the migrated Postgres (pending the wave run).
"""

from __future__ import annotations

from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import assert_scope_in_index_cond
from app_plan import explain_last
from app_plan import rows_read
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.db.list_indexes import LEGAL_ACCEPTANCE_INDEXES
from app.legal import acceptance_queries
from tests.fixtures.query_budget import count_at_two_sizes
from tests.fixtures.seed_cache import Seed
from tests.fixtures.tag_world import make_org
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

ROWS = 8000
PAGE = 20


def _seed(conn: Connection) -> dict[str, Any]:
    with Session(bind=conn) as session:
        user_id = make_user(session, "legal-plans").id
        org_a, org_b = make_org(session, "legal_a"), make_org(session, "legal_b")
        orgs = {"a": (org_a.id, str(org_a.uuid)), "b": (org_b.id, str(org_b.uuid))}
        session.commit()
    for spec in LEGAL_ACCEPTANCE_INDEXES:
        conn.execute(text(spec.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS")))
    conn.execute(
        text(
            "INSERT INTO legal_acceptance (uuid, user_id, document_key, version, sha256, "
            "accepted_at, organization_id, organization_uuid) "
            "SELECT gen_random_uuid(), :user, 'plan-doc', '1', "
            "md5(g::text) || md5(g::text || 'x'), now() - g * interval '1 minute', "
            "CASE WHEN g % 2 = 0 THEN :org_a ELSE :org_b END, "
            "CASE WHEN g % 2 = 0 THEN CAST(:uuid_a AS uuid) ELSE CAST(:uuid_b AS uuid) END "
            "FROM generate_series(1, :n) g"
        ),
        {
            "user": user_id,
            "org_a": orgs["a"][0],
            "org_b": orgs["b"][0],
            "uuid_a": orgs["a"][1],
            "uuid_b": orgs["b"][1],
            "n": ROWS,
        },
    )
    return {"user": user_id, "org_a": orgs["a"][0]}


PLAN_SEED = Seed(_seed, sources=(make_user, make_org))


def _page(db, org, cursor=None, limit=PAGE):
    return acceptance_queries.list_acceptances_with_email(db, org, cursor=cursor, limit=limit)


def test_the_instance_wide_page_reads_the_recency_index_backward_with_no_sort(
    seed_session, seed_handle
):
    rows, cursor = _page(seed_session, None)
    assert len(rows) == PAGE and cursor is not None, "control: a full page and a next cursor"

    plan = explain_last(seed_session, lambda: _page(seed_session, None), analyze=True)

    assert_index_used(plan, "ix_legal_acceptance_accepted_at_id")
    assert_no_seq_scan(plan, "legal_acceptance")
    assert_no_sort(plan)
    assert rows_read(plan, "legal_acceptance") <= PAGE + 1


def test_an_organizations_page_has_the_organization_in_the_index_condition(
    seed_session, seed_handle
):
    org = seed_handle["org_a"]
    rows, _ = _page(seed_session, org)
    assert len(rows) == PAGE and all(r.organization_id == org for r, _ in rows)

    plan = explain_last(seed_session, lambda: _page(seed_session, org), analyze=True)

    assert_index_used(plan, "ix_legal_acceptance_org_accepted_at_id")
    assert_scope_in_index_cond(plan, "legal_acceptance", "organization_id")
    assert_no_sort(plan)
    assert rows_read(plan, "legal_acceptance") <= PAGE + 1


def test_a_deep_page_starts_at_the_cursor_instead_of_reading_what_came_before(
    seed_session, seed_handle
):
    cursor = None
    for _ in range(50):
        _, cursor = _page(seed_session, None, cursor)
    assert cursor is not None

    plan = explain_last(seed_session, lambda: _page(seed_session, None, cursor), analyze=True)

    assert_index_used(plan, "ix_legal_acceptance_accepted_at_id")
    assert rows_read(plan, "legal_acceptance") <= PAGE + 1, "a deep page read the rows before it"


def test_a_page_costs_the_same_statements_at_two_sizes(seed_session, seed_handle):
    got: list[int] = []

    def call(size: int) -> None:
        rows, _ = _page(seed_session, None, limit=size)
        got[:] = [r.id for r, _ in rows]

    def control(size: int) -> None:
        assert len(got) == size, f"control: {len(got)} rows, {size} asked"

    count_at_two_sizes(call, seed_session.connection(), budget=1, control=control)
