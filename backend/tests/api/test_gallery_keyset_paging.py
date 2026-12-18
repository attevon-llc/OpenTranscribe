"""``GET /files`` and ``GET /collections/{uuid}/media`` page by keyset cursor.

Needs the migrated Postgres (pending the wave run). The walk inserts a file between page 1 and
page 2 (``fixtures.keyset_walk``): the OFFSET route repeated the last row of page 1 (the new
file pushed it onto page 2), and the collection route also had no ``id`` tie-break, so rows with
equal sort keys could come back in a different order on each page. Every sort key is walked,
with ties and NULLs in the nullable ones, against the order of one unpaged read.

The plan half captures ``page_media_files`` for the default "mine" sort and EXPLAINs it with
``enable_seqscan = off`` (``tests/app_plan.py``); ``ix_media_file_user_upload_time_id`` is
created in the module's template clone (``ddl_session``), as the runner would.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from fixtures.keyset_walk import api_fetch
from fixtures.keyset_walk import assert_each_once
from fixtures.keyset_walk import walk_pages
from fixtures.media_rows import add_collection
from fixtures.media_rows import add_media_file
from sqlalchemy import text

from app.db.list_indexes import GALLERY_USER_UPLOAD
from app.models.collection import CollectionMember
from app.models.media import MediaFile
from app.services.files.file_route_queries import gallery_keyset
from app.services.files.file_route_queries import gallery_page
from app.services.files.file_route_queries import page_media_files

T0 = datetime(2026, 11, 1, tzinfo=UTC)
SORTS = ["upload_time", "completed_at", "filename", "duration", "file_size"]


def _library(db, owner) -> list[MediaFile]:
    """Seven files with ties on every sort key and a NULL in each nullable one."""
    rows = []
    for i in range(7):
        rows.append(
            add_media_file(
                db,
                owner.id,
                prefix=f"kspage{i % 3}",
                filename=f"same-{i % 3}.wav",
                upload_time=T0 + timedelta(minutes=i % 3),
                completed_at=None if i % 4 == 0 else T0 + timedelta(hours=i % 2),
                duration=None if i % 5 == 0 else float(i % 2),
                file_size=1000 + i % 2,
            )
        )
    return rows


@pytest.mark.parametrize("sort_order", ["asc", "desc"])
@pytest.mark.parametrize("sort_by", SORTS)
def test_a_file_uploaded_between_two_gallery_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session, sort_by, sort_order
):
    originals = _library(db_session, normal_user)
    fetch = api_fetch(
        client,
        "/api/files",
        params={"limit": 2, "ownership": "mine", "sort_by": sort_by, "sort_order": sort_order},
        headers=user_token_headers,
    )

    seen = walk_pages(fetch, between=lambda: add_media_file(db_session, normal_user.id))

    # The new file sorts before the cursor on some sorts and after it on others; either way
    # every original row comes back exactly once and nothing twice.
    original = {str(f.uuid) for f in originals}
    assert_each_once([k for k in seen if k in original], original)
    assert len(seen) == len(set(seen)), "a row repeated across pages"


def test_the_walk_returns_the_unpaged_order(client, user_token_headers, normal_user, db_session):
    _library(db_session, normal_user)
    params = {"ownership": "mine", "sort_by": "completed_at", "sort_order": "desc"}
    whole = client.get("/api/files", params={**params, "limit": 100}, headers=user_token_headers)
    assert whole.status_code == 200, whole.text
    expected = [row["uuid"] for row in whole.json()["items"]]
    assert len(expected) == 7

    seen = walk_pages(
        api_fetch(client, "/api/files", params={**params, "limit": 3}, headers=user_token_headers)
    )

    assert seen == expected


def test_only_the_first_page_carries_the_total(client, user_token_headers, normal_user, db_session):
    _library(db_session, normal_user)
    first = client.get(
        "/api/files", params={"limit": 3, "ownership": "mine"}, headers=user_token_headers
    ).json()
    assert (first["total"], first["has_more"]) == (7, True)
    second = client.get(
        "/api/files",
        params={"limit": 3, "ownership": "mine", "cursor": first["next_cursor"]},
        headers=user_token_headers,
    ).json()
    assert second["total"] is None
    assert len(second["items"]) == 3


def test_a_file_added_to_a_collection_between_two_pages_is_neither_repeated_nor_skipped(
    client, user_token_headers, normal_user, db_session
):
    originals = _library(db_session, normal_user)
    collection = add_collection(db_session, normal_user, originals)
    fetch = api_fetch(
        client,
        f"/api/collections/{collection.uuid}/media",
        params={"limit": 2, "sort_by": "filename", "sort_order": "asc"},
        headers=user_token_headers,
    )

    def add_one() -> None:
        late = add_media_file(db_session, normal_user.id, filename="aaa.wav")
        db_session.add(CollectionMember(collection_id=collection.id, media_file_id=late.id))
        db_session.commit()

    seen = walk_pages(fetch, between=add_one)

    assert_each_once(seen, {str(f.uuid) for f in originals})


def test_a_foreign_cursor_is_422(client, user_token_headers):
    response = client.get("/api/files", params={"cursor": "x"}, headers=user_token_headers)
    assert response.status_code == 422, response.text
    assert response.json() == {"detail": {"code": "invalid_cursor"}}


def test_a_cursor_from_another_sort_is_422(client, user_token_headers, normal_user, db_session):
    _library(db_session, normal_user)
    first = client.get(
        "/api/files",
        params={"limit": 2, "ownership": "mine", "sort_by": "filename"},
        headers=user_token_headers,
    ).json()
    # A filename cursor read as an upload_time cursor: the string is not a timestamp.
    response = client.get(
        "/api/files",
        params={"limit": 2, "ownership": "mine", "cursor": first["next_cursor"]},
        headers=user_token_headers,
    )
    assert response.status_code == 422, response.text


def test_gallery_page_seeks_on_the_user_upload_time_index(ddl_session, ddl_normal_user):
    ddl_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type, status, upload_time) "
            "SELECT gen_random_uuid(), :user, 'f' || g, 'galplan/' || :salt || '/' || g, 1, "
            "'audio/mpeg', 'completed', now() - g * interval '1 minute' "
            "FROM generate_series(1, 3000) g"
        ),
        {"user": ddl_normal_user.id, "salt": uuid.uuid4().hex},
    )
    ddl_session.execute(
        text(GALLERY_USER_UPLOAD.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
    )
    ddl_session.execute(text("ANALYZE media_file"))
    keyset = gallery_keyset("upload_time", "desc")
    query = ddl_session.query(MediaFile).filter(MediaFile.user_id == ddl_normal_user.id)
    first, cursor, total = gallery_page(
        query, sort_by="upload_time", sort_order="desc", cursor=None, limit=50
    )
    assert (len(first), total) == (50, 3000) and cursor is not None
    assert keyset.parse(cursor) == (first[-1].upload_time, first[-1].id)

    plan = explain_last(
        ddl_session, lambda: page_media_files(query, keyset, cursor, 50), forced=True
    )

    assert_index_used(plan, GALLERY_USER_UPLOAD.name)
    assert_no_seq_scan(plan, "media_file")
