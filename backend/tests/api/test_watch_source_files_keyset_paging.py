"""``GET /watch-sources/{uuid}/files`` pages by keyset cursor.

Needs the migrated Postgres (pending the wave run). Red against the OFFSET route: it ignored
``cursor``, so a walk served page 1 again, and rows sharing one ``created_at`` (a scan tracks
many files in one transaction) had no tie-break. The plan half EXPLAINs the captured page
statement with ``enable_seqscan = off`` (``tests/app_plan.py``).
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fastapi import status
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from sqlalchemy import text

from app.db.list_indexes import WATCH_SOURCE_FILE_RECENT
from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile
from app.services.watch_sources.watch_source_queries import list_file_history

BASE = "/api/watch-sources"


def _make_source(db, owner) -> WatchSource:
    source = WatchSource(
        uuid=uuid_pkg.uuid4(),
        user_id=owner.id,
        created_by=owner.id,
        name=f"watch-{uuid_pkg.uuid4().hex[:8]}",
        source_type="local",
        is_enabled=True,
        local_path=f"pytest/{uuid_pkg.uuid4().hex[:8]}",
    )
    db.add(source)
    db.commit()
    db.refresh(source)
    return source


def _make_row(db, source, **overrides) -> WatchSourceFile:
    values = {
        "uuid": uuid_pkg.uuid4(),
        "watch_source_id": source.id,
        "remote_path": f"/watch/{uuid_pkg.uuid4().hex}.mp4",
        "filename": f"{uuid_pkg.uuid4().hex[:8]}.mp4",
        "status": "imported",
        **overrides,
    }
    row = WatchSourceFile(**values)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def test_a_file_tracked_between_two_pages_is_neither_repeated_nor_skipped(
    client, db_session, normal_user, user_token_headers
):
    """A scan tracking new files while someone pages pushed rows onto the next page with
    OFFSET (a repeat); every row here shares one ``created_at``, so only the id tie-break
    keeps the order total."""
    source = _make_source(db_session, normal_user)
    stamp = datetime(2026, 11, 1, tzinfo=UTC)
    originals = [_make_row(db_session, source, created_at=stamp) for _ in range(5)]
    fetch = api_fetch(
        client,
        f"{BASE}/{source.uuid}/files",
        params={"limit": 2},
        headers=user_token_headers,
        items="files",
    )

    seen = walk_pages(fetch, between=lambda: _make_row(db_session, source))

    original = {str(r.uuid) for r in originals}
    assert_each_once([k for k in seen if k in original], original)
    assert len(seen) == len(set(seen))


def test_a_foreign_file_history_cursor_is_422(client, db_session, normal_user, user_token_headers):
    source = _make_source(db_session, normal_user)
    response = client.get(
        f"{BASE}/{source.uuid}/files", params={"cursor": "zz"}, headers=user_token_headers
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_the_file_history_page_seeks_on_the_source_created_index(ddl_session, ddl_normal_user):
    source = _make_source(ddl_session, ddl_normal_user)
    ddl_session.execute(
        text(
            "INSERT INTO watch_source_file (uuid, watch_source_id, remote_path, filename, "
            "status, retry_count, created_at) SELECT gen_random_uuid(), :s, '/w/' || g, "
            "'f' || g, 'imported', 0, now() - g * interval '1 second' "
            "FROM generate_series(1, 3000) g"
        ),
        {"s": source.id},
    )
    ddl_session.execute(
        text(
            WATCH_SOURCE_FILE_RECENT.create_sql().replace(
                "INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"
            )
        )
    )
    ddl_session.execute(text("ANALYZE watch_source_file"))

    def page(cursor):
        return list_file_history(
            ddl_session, source.id, status=None, name_contains=None, cursor=cursor, limit=50
        )

    first, cursor = page(None)
    assert len(first) == 50 and cursor is not None

    plan = explain_last(ddl_session, lambda: page(cursor), forced=True)

    assert_index_used(plan, WATCH_SOURCE_FILE_RECENT.name)
    assert_no_seq_scan(plan, "watch_source_file")
