"""Every statement of ``pipeline_run_queries`` and ``cancelled_run_queries`` is served by an index.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from fixtures.tag_world import make_file

from app.services.transcription import cancelled_run_queries as cq
from app.services.transcription import pipeline_run_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any]) -> None:
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    for c in captured:
        assert_no_seq_scan(app_explain(db, c, forced=True))


def test_run_and_file_lookups_use_an_index(db_session, normal_user):
    file_id = make_file(db_session, normal_user).id
    now = datetime.now(UTC)
    assert_indexed(db_session, lambda: q.task_status(db_session, "t-1"))
    assert_indexed(db_session, lambda: q.task_exists(db_session, "t-1"))
    assert_indexed(db_session, lambda: q.open_transcription_task(db_session, 1))
    assert_indexed(db_session, lambda: q.newer_transcription_task_id(db_session, 1, "t-1", now))
    assert_indexed(db_session, lambda: q.require_file(db_session, file_id))
    assert_indexed(db_session, lambda: q.file_owner_id(db_session, 1))
    assert_indexed(
        db_session,
        lambda: q.file_owner_id_by_uuid(db_session, "00000000-0000-0000-0000-000000000000"),
    )
    assert_indexed(db_session, lambda: q.file_organization_id(db_session, 1))
    assert_indexed(db_session, lambda: q.user_public_uuid(db_session, 1))
    assert_indexed(db_session, lambda: q.count_file_segments(db_session, 1))


def test_vocabulary_terms_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.active_vocabulary_terms(db_session, 1, None))
    assert_indexed(db_session, lambda: q.active_vocabulary_terms(db_session, 1, 5))


def test_cancelling_a_run_reads_it_by_key(db_session):
    assert_indexed(db_session, lambda: cq.mark_task_cancelled(db_session, "t-1"))
    assert_indexed(db_session, lambda: cq.mark_open_task_cancelled(db_session, "t-1"))


def test_bulk_insert_and_count_round_trip(db_session, normal_user):
    file_id = make_file(db_session, normal_user).id
    record = {
        "uuid": uuid.uuid4(),
        "media_file_id": file_id,
        "start_time": 0.0,
        "end_time": 1.0,
        "text": "hello",
    }
    assert q.count_file_segments(db_session, file_id) == 0
    assert_indexed(db_session, lambda: q.bulk_insert_segments(db_session, [record]))
    assert q.count_file_segments(db_session, file_id) == 1
