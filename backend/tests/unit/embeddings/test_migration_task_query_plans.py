"""The embedding migration tasks' statements: per-file reads use an index, the count is ONE statement.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import select

from app.models.media import MediaFile
from app.services.embeddings import migration_task_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


def test_the_per_file_read_uses_an_index(db_session):
    assert_indexed(db_session, lambda: q.speakers_of_file(db_session, 1))


@pytest.mark.parametrize("count", [1, 100])
def test_the_embeddable_counts_are_one_statement_whatever_the_batch(db_session, count):
    assert_statements(
        db_session, lambda: q.embeddable_speaker_counts(db_session, list(range(1, count + 1)))
    )


def test_the_file_listings_and_the_reset_are_one_statement_each(db_session):
    assert_statements(db_session, lambda: q.completed_files_with_unpredicted_speakers(db_session))
    assert_statements(db_session, lambda: q.completed_files_with_speakers(db_session))
    assert_statements(
        db_session,
        lambda: q.reset_predicted_attributes(db_session, select(MediaFile.id), [1, 2]),
    )
