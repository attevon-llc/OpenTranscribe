"""Every statement of ``search_task_queries`` is served by an index, or is a counted aggregate.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index. The
whole-table key reads page by keyset, so they read the primary-key index; the three counts and
the completed-corpus bounds are aggregates over a status the table is not indexed for, so a
sequential scan of ``media_file`` / ``speaker`` is allowed for those (named below). Needs
Postgres; every test is rolled back.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.models.media import FileStatus
from app.services.search import search_task_queries as q

pytestmark = pytest.mark.unit

_AGGREGATES = (
    "count_completed_files",
    "count_files_not_in",
    "count_speakers",
    "completed_corpus_bounds",
)


def _plans(db, call: Callable[[], Any]) -> list[dict[str, Any]]:
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=True) for c in captured]


def assert_indexed(db, call: Callable[[], Any]) -> None:
    for plan in _plans(db, call):
        assert_no_seq_scan(plan)


def test_whole_table_key_reads_page_by_the_primary_key(db_session):
    assert_indexed(db_session, lambda: q.all_file_ids(db_session))
    assert_indexed(db_session, lambda: q.all_file_uuids(db_session))
    assert_indexed(db_session, lambda: q.all_speaker_uuids(db_session))


def test_presence_rechecks_are_one_statement_on_an_index(db_session):
    keys = [str(uuid.uuid4()) for _ in range(3)]
    for call in (
        lambda: q.present_file_ids(db_session, [1, 2, 3]),
        lambda: q.present_file_uuids(db_session, keys),
        lambda: q.present_speaker_uuids(db_session, keys),
    ):
        assert len(_plans(db_session, call)) == 1
        assert_indexed(db_session, call)


def test_aggregates_are_named_and_still_run(db_session):
    assert q.count_completed_files(db_session) >= 0
    assert q.count_files_not_in(db_session, {FileStatus.ERROR}) >= 0
    assert q.count_speakers(db_session) >= 0
    assert q.completed_corpus_bounds(db_session) is not None
    assert len(_AGGREGATES) == 4


def test_batch_reads_by_id_or_uuid_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.completed_file_ids_after(db_session, 0, 10, 5))
    assert_indexed(db_session, lambda: q.owner_ids_by_file_uuid(db_session, [1, 2]))
    assert_indexed(db_session, lambda: q.completed_files_by_uuid(db_session, [str(uuid.uuid4())]))
    assert_indexed(db_session, lambda: q.collection_ids_of_file(db_session, 1))
    assert_indexed(db_session, lambda: q.tag_name_rows(db_session, [1, 2]))
    assert_indexed(db_session, lambda: q.file_segments_in_reading_order(db_session, 1))
    assert_indexed(db_session, lambda: q.index_speaker_rows(db_session, [1, 2]))
    assert_indexed(db_session, lambda: q.files_for_index_page(db_session, [1, 2]))
    assert_indexed(db_session, lambda: q.speaker_label_row(db_session, 1))
    assert_indexed(db_session, lambda: q.file_id_and_owner(db_session, str(uuid.uuid4())))
    assert_indexed(db_session, lambda: q.file_title_row(db_session, str(uuid.uuid4())))


def test_owner_scoped_and_maintenance_reads_use_an_index(db_session):
    assert_indexed(
        db_session, lambda: q.user_completed_file_ids(db_session, 1, [str(uuid.uuid4())])
    )
    assert_indexed(db_session, lambda: q.user_completed_file_ids(db_session, 1))
    assert_indexed(db_session, lambda: q.files_missing_facts(db_session, 10))
    assert_indexed(db_session, lambda: q.count_files_missing_facts(db_session))
    assert_indexed(db_session, lambda: q.completed_files_with_segments(db_session))
