"""``GET /files/management/stuck`` does bounded, set-based work for every page.

It used to scan the whole stuck list on every page (one statement per candidate, plus the
per-file transcript and access reads, up to 500 files a page). Now a page is one keyset query
past the cursor with the caller's visibility inside it, one batched transcript read, and a hard
bound on the files one request examines. Red against the old code: the statement count grew
with the page size and with the number of stuck files, and page N read every earlier page.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy import event

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.jobs import stuck_file_listing
from app.services.jobs import stuck_file_recovery
from tests.fixtures.query_budget import count_at_two_sizes
from tests.fixtures.query_budget import count_statements

pytestmark = pytest.mark.unit

_STUCK = "/api/files/management/stuck"


def _make_stuck(db, owner, count: int, *, status: FileStatus = FileStatus.ERROR) -> list[str]:
    """``count`` files the sweep reports (no task, past the threshold), as public uuids."""
    rows = []
    for _ in range(count):
        file_uuid = uuid.uuid4()
        rows.append(
            MediaFile(
                uuid=file_uuid,
                filename=f"{file_uuid}.wav",
                storage_path=f"media/test/{file_uuid}.wav",
                content_type="audio/wav",
                file_size=1,
                user_id=owner.id,
                status=status,
                upload_time=datetime.now(UTC) - timedelta(hours=9),
            )
        )
    db.add_all(rows)
    db.commit()
    return [str(r.uuid) for r in rows]


@contextmanager
def _media_file_rows_read(db) -> Iterator[list[int]]:
    """The row counts the driver reported for every statement that reads ``media_file``."""
    seen: list[int] = []

    def after(_conn, cursor, statement, _parameters, _context, _many):
        if re.search(r"\bFROM media_file\b", statement) and statement.lstrip().startswith("SELECT"):
            seen.append(cursor.rowcount)

    conn = db.connection()
    event.listen(conn, "after_cursor_execute", after)
    try:
        yield seen
    finally:
        event.remove(conn, "after_cursor_execute", after)


def _get(client, headers, **params):
    response = client.get(_STUCK, params=params, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_page_costs_the_same_statements_at_two_page_sizes(
    client, db_session, normal_user, user_token_headers
):
    _make_stuck(db_session, normal_user, 12)
    got: dict[int, int] = {}

    def call(size: int) -> None:
        got[size] = len(_get(client, user_token_headers, limit=size)["stuck_files"])

    def control(size: int) -> None:
        assert got[size] == size, f"control: {got[size]} files listed, {size} asked"

    count_at_two_sizes(call, db_session.connection(), small=2, large=12, budget=10, control=control)


def test_the_statements_do_not_grow_with_the_number_of_stuck_files(
    client, db_session, normal_user, user_token_headers
):
    counts: list[tuple[int, int]] = []
    for total in (12, 40):
        _make_stuck(db_session, normal_user, total - ((counts and 12) or 0))
        with count_statements(db_session.connection()) as log:
            body = _get(client, user_token_headers, limit=10)
        assert len(body["stuck_files"]) == 10, "control: a full page"
        assert body["next_cursor"], "control: more files than the page"
        counts.append((log.logical, log.count))

    assert counts[0] == counts[1], f"statements grew with the stuck files: {counts}"


def test_page_n_plus_one_does_not_read_the_earlier_pages(
    client, db_session, normal_user, user_token_headers
):
    made = _make_stuck(db_session, normal_user, 120)
    cursor = None
    for _ in range(8):
        body = _get(client, user_token_headers, limit=10, **({"cursor": cursor} if cursor else {}))
        cursor = body["next_cursor"]
    assert cursor, "control: a ninth page exists"

    with _media_file_rows_read(db_session) as rows:
        body = _get(client, user_token_headers, limit=10, cursor=cursor)

    assert len(body["stuck_files"]) == 10
    assert sum(rows) <= stuck_file_listing.MAX_EXAMINED_PER_PAGE + 1
    assert sum(rows) < len(made) - 80, f"page 9 read {sum(rows)} of {len(made)} rows"


def test_the_pages_walk_every_file_once_in_key_order(
    client, db_session, normal_user, user_token_headers
):
    made = _make_stuck(db_session, normal_user, 33)
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        body = _get(client, user_token_headers, limit=10, **({"cursor": cursor} if cursor else {}))
        seen += [row["uuid"] for row in body["stuck_files"]]
        cursor = body["next_cursor"]
        if cursor is None:
            break

    assert seen == made, "the listing is not every file once, oldest key first"


def test_a_request_examines_a_bounded_number_of_files(
    client, db_session, normal_user, user_token_headers, monkeypatch
):
    """Files that look stuck but are running are examined, not listed: the work stops at the bound."""
    running_rows = []
    for _ in range(stuck_file_listing.MAX_EXAMINED_PER_PAGE + 60):
        file_uuid = uuid.uuid4()
        running_rows.append(
            MediaFile(
                uuid=file_uuid,
                filename=f"{file_uuid}.wav",
                storage_path=f"media/test/{file_uuid}.wav",
                content_type="audio/wav",
                file_size=1,
                user_id=normal_user.id,
                status=FileStatus.PROCESSING,
                active_task_id=f"task-{file_uuid}",
                task_last_update=datetime.now(UTC) - timedelta(hours=9),
            )
        )
    db_session.add_all(running_rows)
    db_session.commit()
    lookups: list[str] = []

    def running(file):
        lookups.append(file.active_task_id)
        return "STARTED"

    monkeypatch.setattr(stuck_file_recovery, "celery_task_state", running)

    body = _get(client, user_token_headers, limit=10)

    assert body["stuck_files"] == []
    assert body["next_cursor"], "more files remain past the bound"
    assert len(lookups) <= stuck_file_listing.MAX_EXAMINED_PER_PAGE
    assert len(lookups) > 0, "control: the running files were examined"
