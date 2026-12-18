"""``GET /tasks`` pages by keyset cursor.

Needs the migrated Postgres (pending the wave run). Red against the OFFSET route: it ignored
``cursor``, so a walk served page 1 again; a file uploaded between two pages pushed a row onto
the next one. The plan half EXPLAINs the captured page statement with ``enable_seqscan = off``
(``tests/app_plan.py``): the sort key is a lateral column, so the claim is "no sequential scan
of ``media_file``", the scope index reads the caller's files.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from fixtures.media_rows import add_media_file
from sqlalchemy import text

from app.models.media import MediaFile
from app.services.jobs.task_list_query import TaskListFilters
from app.services.jobs.task_list_query import list_task_page
from app.services.jobs.task_list_query import visible_files_query


def test_a_file_uploaded_between_two_task_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    t0 = datetime(2026, 11, 1, tzinfo=UTC)
    originals = [
        add_media_file(
            db_session, normal_user.id, prefix="kstask", upload_time=t0 + timedelta(minutes=i % 2)
        )
        for i in range(5)
    ]

    def fetch(cursor: str | None) -> tuple[list[str], str | None]:
        params: dict[str, Any] = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        response = client.get("/api/tasks", params=params, headers=user_token_headers)
        assert response.status_code == 200, response.text
        body = response.json()
        return [row["media_file_id"] for row in body["items"]], body["next_cursor"]

    seen = walk_pages(fetch, between=lambda: add_media_file(db_session, normal_user.id))

    original = {str(f.uuid) for f in originals}
    assert_each_once([k for k in seen if k in original], original)
    assert len(seen) == len(set(seen))


def test_a_foreign_task_cursor_is_422(client, user_token_headers):
    response = client.get("/api/tasks", params={"cursor": "zz"}, headers=user_token_headers)
    assert response.status_code == 422, response.text


def test_the_task_page_reads_the_callers_files_by_index(ddl_session, ddl_normal_user):
    ddl_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type, status) SELECT gen_random_uuid(), :user, 'f' || g, "
            "'taskplan/' || :salt || '/' || g, 1, 'audio/mpeg', 'completed' "
            "FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id, "salt": uuid.uuid4().hex},
    )
    ddl_session.execute(text("ANALYZE media_file"))
    base = visible_files_query(
        ddl_session, MediaFile.user_id == ddl_normal_user.id, include_quarantined=False
    )
    filters = TaskListFilters(
        status=None, task_type=None, age_filter=None, date_from=None, date_to=None
    )
    first, cursor = list_task_page(ddl_session, base, filters=filters, cursor=None, page_size=25)
    assert len(first) == 25 and cursor is not None

    plan = explain_last(
        ddl_session,
        lambda: list_task_page(ddl_session, base, filters=filters, cursor=cursor, page_size=25),
        forced=True,
    )

    assert_no_seq_scan(plan, "media_file")
