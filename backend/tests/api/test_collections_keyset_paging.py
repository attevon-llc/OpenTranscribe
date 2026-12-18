"""``GET /collections`` and ``GET /collections/{uuid}/shares`` page by keyset cursor.

Needs the migrated Postgres (pending the wave run). Red against the OFFSET routes: the
collection page was ``IN (...)`` with no ORDER BY at all, so two requests could return
overlapping or disjoint slices; the share page had no ``id`` tie-break. The plan half EXPLAINs
the captured page statements with ``enable_seqscan = off`` (``tests/app_plan.py``).
"""

from __future__ import annotations

import uuid

from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from fixtures.media_rows import add_collection
from sqlalchemy import text

from app.db.list_indexes import COLLECTION_SHARE_RECENT
from app.models.collection import Collection
from app.services.media_collections.collection_queries import list_shares
from app.services.media_collections.collection_queries import page_own_collection_ids


def test_a_collection_created_between_two_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    originals = [add_collection(db_session, normal_user, name=f"kscol-{i}") for i in range(5)]
    fetch = api_fetch(
        client,
        "/api/collections",
        params={"limit": 2, "ownership": "mine"},
        headers=user_token_headers,
    )

    seen = walk_pages(fetch, between=lambda: add_collection(db_session, normal_user, name="late"))

    original = {str(c.uuid) for c in originals}
    assert_each_once([k for k in seen if k in original], original)
    assert len(seen) == len(set(seen))


def test_a_foreign_collection_cursor_is_422(client, user_token_headers):
    response = client.get("/api/collections", params={"cursor": "zz"}, headers=user_token_headers)
    assert response.status_code == 422, response.text


def test_own_collection_ids_page_by_primary_key(db_session, normal_user):
    made = [add_collection(db_session, normal_user, name=f"kspk-{i}") for i in range(4)]
    ids = sorted(c.id for c in made)
    page = page_own_collection_ids(
        db_session,
        ids,
        user_id=normal_user.id,
        organization_id=None,
        tenant_pred=Collection.organization_id.is_(None),
        after_id=ids[0],
        limit=2,
    )
    # limit + 1 rows when more exist, in id order, strictly after the cursor id.
    assert page == ids[1:4]


def test_the_share_page_seeks_on_the_collection_created_index(ddl_session, ddl_normal_user):
    collection = add_collection(
        ddl_session, ddl_normal_user, name=f"sharesplan-{uuid.uuid4().hex[:6]}"
    )
    ddl_session.execute(
        text(
            "INSERT INTO user_group (uuid, name, owner_id) "
            "SELECT gen_random_uuid(), 'g' || g, :user FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id},
    )
    ddl_session.execute(
        text(
            "INSERT INTO collection_share (uuid, collection_id, shared_by_id, target_type, "
            "target_group_id, permission, created_at) "
            "SELECT gen_random_uuid(), :c, :user, 'group', id, 'viewer', "
            "now() - id * interval '1 second' FROM user_group WHERE owner_id = :user"
        ),
        {"c": collection.id, "user": ddl_normal_user.id},
    )
    ddl_session.execute(
        text(
            COLLECTION_SHARE_RECENT.create_sql().replace(
                "INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"
            )
        )
    )
    ddl_session.execute(text("ANALYZE collection_share"))
    first, cursor = list_shares(ddl_session, collection.id, cursor=None, limit=50)
    assert len(first) == 50 and cursor is not None

    plan = explain_last(
        ddl_session,
        lambda: list_shares(ddl_session, collection.id, cursor=cursor, limit=50),
        forced=True,
    )

    assert_index_used(plan, COLLECTION_SHARE_RECENT.name)
    assert_no_seq_scan(plan, "collection_share")
