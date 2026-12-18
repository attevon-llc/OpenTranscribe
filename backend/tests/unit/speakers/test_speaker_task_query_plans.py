"""Every statement of ``speaker_task_queries`` is served by an index. Needs Postgres.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
The batch reads (``profiles_by_id``, ``speaker_ids_by_profile``, ``speakers_with_profiles``)
must be ONE statement however many profiles are asked for. Every test is rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.services.speakers import speaker_task_queries as q

pytestmark = pytest.mark.unit


def _plans(db, call: Callable[[], Any]) -> list[dict[str, Any]]:
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=True) for c in captured]


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    plans = _plans(db, call)
    assert len(plans) == statements
    for plan in plans:
        assert_no_seq_scan(plan)


def test_single_speaker_reads_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.speaker_exists(db_session, 1))
    assert_indexed(db_session, lambda: q.speaker_by_label(db_session, 1, 1, "SPEAKER_00"))
    assert_indexed(db_session, lambda: q.file_speaker_by_label(db_session, 1, "SPEAKER_00"))
    assert_indexed(db_session, lambda: q.speakers_with_predicted_gender(db_session, 1))
    assert_indexed(db_session, lambda: q.file_speaker_ids_ordered(db_session, 1))
    assert_indexed(db_session, lambda: q.count_file_speakers(db_session, 1))


def test_segment_reads_of_a_file_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.speaker_time_spans(db_session, 1))
    assert_indexed(db_session, lambda: q.segment_rows_with_speaker_names(db_session, 1))
    assert_indexed(db_session, lambda: q.segments_with_speakers(db_session, 1))


def test_profile_reads_use_an_index(db_session):
    assert_indexed(db_session, lambda: q.profiles_in_tenant(db_session, 1, None))
    assert_indexed(db_session, lambda: q.profiles_in_tenant(db_session, 1, 7))


@pytest.mark.parametrize("count", [1, 40])
def test_batch_reads_are_one_statement_whatever_the_batch(db_session, count):
    ids = list(range(1, count + 1))
    assert_indexed(db_session, lambda: q.profiles_by_id(db_session, ids))
    assert_indexed(db_session, lambda: q.speaker_ids_by_profile(db_session, ids))
    assert_indexed(db_session, lambda: q.speakers_with_profiles(db_session, ids))
