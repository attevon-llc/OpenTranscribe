"""Every statement of ``media_task_queries`` is served by an index, and the batch write is ONE.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index. The
thumbnail migration stores a whole batch of new paths in one bulk UPDATE, not one per row.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.services.media import media_task_queries as q
from app.tasks.media import thumbnail_migration

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def test_single_file_reads_and_writes_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.waveform_target(db_session, 1))
    assert_indexed(db_session, lambda: q.media_filename(db_session, 1))
    assert_indexed(db_session, lambda: q.audio_stream_index(db_session, 1))
    assert_indexed(db_session, lambda: q.file_duration(db_session, 1))
    assert_indexed(db_session, lambda: q.set_waveform_data(db_session, 1, {"waveform_500": {}}))
    assert_indexed(db_session, lambda: q.set_thumbnail_path(db_session, 1, "a/thumbnail.webp"))
    assert_indexed(
        db_session, lambda: q.set_thumbnail_paths(db_session, {1: "a.webp", 2: "b.webp"})
    )


@pytest.mark.parametrize("skip_existing", [True, False])
def test_waveform_candidates_use_an_index(db_session, skip_existing):
    assert_indexed(
        db_session,
        lambda: q.waveform_candidates(db_session, file_id=1, skip_existing=skip_existing),
    )
    assert_indexed(
        db_session,
        lambda: q.waveform_candidates(db_session, file_id=None, skip_existing=skip_existing),
    )


def test_thumbnail_pages_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.jpeg_thumbnail_page(db_session, 0, 21))
    assert_indexed(db_session, lambda: q.thumbnail_less_video_page(db_session, 0, 51))


@pytest.mark.parametrize("count", [1, 12])
def test_a_batch_of_thumbnail_paths_is_one_statement(db_session, monkeypatch, count):
    @contextmanager
    def scope():
        yield db_session

    monkeypatch.setattr(thumbnail_migration, "session_scope", scope)
    paths = {file_id: f"{file_id}/thumbnail.webp" for file_id in range(1, count + 1)}

    captured = capture(db_session, lambda: thumbnail_migration._store_thumbnail_paths(paths))

    assert len(captured) == 1
