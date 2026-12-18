"""``GET /api/tasks`` filters, orders and pages in SQL, not Python (issue #1337, K1).

It used to load every visible file and every task row, then slice in Python: 4.3 s for a
20,000-file owner. These tests pin the three properties the rewrite must keep.

* The statement count does not grow with the number of files or tasks (n=2 versus n=12, with a
  control that the pages really held that many rows).
* Keyset paging (``limit`` + ``cursor``) returns exactly the rows the old Python filter kept,
  each once, in a stable order that does not reorder files whose timestamps tie.
* A file's current task is its ``active_task_id`` row, else its newest row.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from fixtures.cursor_pages import walk_pages

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.task import Task as TaskModel
from tests.fixtures.query_budget import count_statements


def _file(db, user, name, status=FileStatus.COMPLETED, **extra):
    media_file = MediaFile(
        user_id=user.id,
        filename=name,
        storage_path=f"{user.id}/{name}",
        file_size=1024,
        content_type="video/mp4",
        status=status,
        **extra,
    )
    db.add(media_file)
    db.flush()
    return media_file


def _task(db, user, media_file, *, status="completed", task_type="transcription", age_hours=0.0):
    row = TaskModel(
        id=str(uuid.uuid4()),
        user_id=user.id,
        media_file_id=media_file.id,
        task_type=task_type,
        status=status,
        progress=1.0,
        created_at=datetime.now(UTC) - timedelta(hours=age_hours),
    )
    db.add(row)
    db.flush()
    return row


def _seed(db, user, n_files, tasks_per_file=3):
    files = []
    for i in range(n_files):
        media_file = _file(db, user, f"budget_{uuid.uuid4().hex}_{i}.mp4")
        for j in range(tasks_per_file):
            _task(db, user, media_file, age_hours=j + 1, task_type=f"stage_{j}")
        files.append(media_file)
    db.commit()
    return files


def _pages(actor, **params) -> list[list[dict]]:
    """Every page of ``GET /api/tasks`` for ``params``, walked by cursor to the end."""

    def fetch(cursor: str | None) -> tuple[list[dict], str | None]:
        query = dict(params, **({"cursor": cursor} if cursor else {}))
        response = actor.get("/api/tasks", params=query)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["has_more"] is (body["next_cursor"] is not None)
        return body["items"], body["next_cursor"]

    pages: list[list[dict]]
    pages, cursors = walk_pages(fetch)
    assert cursors[-1] is None, "the task list cursor never reached the end"
    return pages


def _ours(payload, files):
    wanted = {str(f.uuid) for f in files}
    return [item for item in payload["items"] if item["media_file_id"] in wanted]


def test_statement_count_is_flat_in_files_and_tasks(as_owner):
    small = _seed(as_owner.db, as_owner.user, 2)
    with count_statements(as_owner.db.connection()) as log_small:
        r_small = as_owner.get("/api/tasks?limit=100")
    assert r_small.status_code == 200
    assert len(_ours(r_small.json(), small)) == 2

    more = _seed(as_owner.db, as_owner.user, 10)
    with count_statements(as_owner.db.connection()) as log_large:
        r_large = as_owner.get("/api/tasks?limit=100")
    assert r_large.status_code == 200
    assert len(_ours(r_large.json(), small + more)) == 12

    assert log_large.count == log_small.count, log_large.describe()


def test_the_task_rows_are_not_read_for_files_off_the_page(as_owner):
    """Only the page's rows are materialised: a 1-row page reads one row, not all of them."""
    files = _seed(as_owner.db, as_owner.user, 12)

    with count_statements(as_owner.db.connection()) as log:
        response = as_owner.get("/api/tasks?limit=1")

    assert response.status_code == 200, response.text
    body = response.json()
    assert (len(body["items"]), body["limit"], body["has_more"]) == (1, 1, True)
    assert not log.matching(r"ORDER BY task\.media_file_id"), log.describe()
    # Control: the twelve files really are behind that one-row page.
    every = [row for page in _pages(as_owner, limit=100) for row in page]
    assert len(_ours({"items": every}, files)) == 12


def test_active_task_beats_a_newer_row_and_otherwise_the_newest_wins(as_owner):
    media_file = _file(as_owner.db, as_owner.user, "active.mp4", status=FileStatus.PROCESSING)
    active = _task(as_owner.db, as_owner.user, media_file, status="in_progress", age_hours=5)
    _task(as_owner.db, as_owner.user, media_file, status="completed", age_hours=1)
    media_file.active_task_id = active.id
    settled = _file(as_owner.db, as_owner.user, "settled.mp4")
    _task(as_owner.db, as_owner.user, settled, status="failed", age_hours=9)
    newest = _task(as_owner.db, as_owner.user, settled, status="completed", age_hours=2)
    as_owner.db.commit()

    items = as_owner.get("/api/tasks?limit=100").json()["items"]
    by_file = {i["media_file_id"]: i for i in items}

    assert by_file[str(media_file.uuid)]["id"] == active.id
    assert by_file[str(settled.uuid)]["id"] == newest.id


def test_filters_and_pages_agree_with_each_other(as_owner):
    for i in range(7):
        f = _file(as_owner.db, as_owner.user, f"flt_{i}.mp4")
        _task(as_owner.db, as_owner.user, f, status="failed" if i < 3 else "completed")
    as_owner.db.commit()

    pages = _pages(as_owner, status="failed", limit=2)

    assert [len(page) for page in pages] == [2, 1]
    rows = [row for page in pages for row in page]
    ids = [row["id"] for row in rows]
    assert len(set(ids)) == 3  # the three failed tasks, none repeated across pages
    assert all(row["status"] == "failed" for row in rows)


def test_equal_timestamps_page_in_a_stable_order(as_owner):
    stamp = datetime.now(UTC) - timedelta(hours=3)
    for i in range(6):
        f = _file(as_owner.db, as_owner.user, f"tie_{i}.mp4")
        row = _task(as_owner.db, as_owner.user, f)
        row.created_at = stamp
    as_owner.db.commit()

    def walk() -> list[str]:
        pages = _pages(as_owner, limit=2, task_type="transcription")
        assert all(len(page) <= 2 for page in pages)
        return [row["id"] for page in pages for row in page]

    ids, again = walk(), walk()

    assert len(ids) == len(set(ids)) >= 6
    assert ids == again


def test_a_file_with_no_task_row_reports_its_file_status(as_owner):
    f = _file(as_owner.db, as_owner.user, "bare.mp4", status=FileStatus.ERROR)
    as_owner.db.commit()

    body = as_owner.get("/api/tasks?status=failed&limit=100").json()

    assert str(f.uuid) in {i["media_file_id"] for i in body["items"]}
