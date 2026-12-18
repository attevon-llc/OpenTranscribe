"""``GET /files/trash`` pages by keyset: a write between two pages neither repeats nor skips a row.

Needs the migrated Postgres (pending the wave run). Red against the OFFSET route: it ignored
``cursor`` and ``limit`` and served page 1 again. The plan half captures ``trash_page`` as the
route builds it and EXPLAINs it with ``enable_seqscan = off`` (``tests/app_plan.py``); the
partial index is created in the module's template clone (``ddl_session``), as the runner would.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from fixtures.media_rows import add_media_file
from sqlalchemy import text

from app.db.list_indexes import TRASH_USER
from app.models.media import MediaFile
from app.services.trash.trash_queries import TRASH_KEYSET
from app.services.trash.trash_queries import trash_page

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _trashed(db, owner, minutes_ago: int) -> MediaFile:
    deleted = NOW - timedelta(minutes=minutes_ago)
    row: MediaFile = add_media_file(
        db,
        owner.id,
        prefix="trashpage",
        deleted_at=deleted,
        deleted_by_user_id=owner.id,
        purge_after=deleted + timedelta(days=30),
        trash_origin="user",
    )
    return row


def test_a_file_trashed_between_two_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    # Two rows share a deletion time: the id tie-break is what keeps them apart across pages.
    originals = [_trashed(db_session, normal_user, m) for m in (10, 20, 20, 30, 40)]
    fetch = api_fetch(client, "/api/files/trash", params={"limit": 2}, headers=user_token_headers)

    seen = walk_pages(fetch, between=lambda: _trashed(db_session, normal_user, 0))

    assert_each_once(seen, {str(f.uuid) for f in originals})


def test_a_foreign_cursor_is_422_not_a_500(client, user_token_headers):
    response = client.get(
        "/api/files/trash", params={"cursor": "not-a-cursor"}, headers=user_token_headers
    )
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": {"code": "invalid_cursor"}}


def test_trash_page_seeks_on_the_partial_user_trash_index(ddl_session, ddl_normal_user):
    ddl_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type, status, deleted_at, deleted_by_user_id, purge_after, trash_origin) "
            "SELECT gen_random_uuid(), :user, 'f' || g, 'trashplan/' || :salt || '/' || g, 1, "
            "'audio/mpeg', 'completed', "
            "CASE WHEN g % 10 = 0 THEN now() - g * interval '1 minute' END, "
            "CASE WHEN g % 10 = 0 THEN :user END, "
            "CASE WHEN g % 10 = 0 THEN now() + interval '30 days' END, "
            "CASE WHEN g % 10 = 0 THEN 'user' END "
            "FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id, "salt": uuid.uuid4().hex},
    )
    ddl_session.execute(
        text(TRASH_USER.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
    )
    ddl_session.execute(text("ANALYZE media_file"))
    query = ddl_session.query(MediaFile).filter(
        MediaFile.deleted_at.is_not(None), MediaFile.user_id == ddl_normal_user.id
    )
    first, cursor = trash_page(query, cursor=None, limit=20)
    assert cursor is not None and len(first) == 20
    assert TRASH_KEYSET.parse(cursor) == (first[-1].deleted_at, first[-1].id)

    plan = explain_last(
        ddl_session, lambda: trash_page(query, cursor=cursor, limit=20), forced=True
    )

    assert_index_used(plan, TRASH_USER.name)
    assert_no_seq_scan(plan, "media_file")
