"""The embedding migration tasks' statements: per-file reads use an index, the count is ONE statement.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import select

from app.models.media import MediaFile
from app.services.embeddings import migration_task_queries as q
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.plan_asserts import assert_statements

pytestmark = pytest.mark.unit


def test_the_per_file_read_uses_an_index(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.speakers_of_file(db_session, 1)))


@pytest.mark.parametrize("count", [1, 100])
def test_the_embeddable_counts_are_one_statement_whatever_the_batch(db_session, count):
    assert_statements(
        capture(
            db_session, lambda: q.embeddable_speaker_counts(db_session, list(range(1, count + 1)))
        )
    )


def test_the_file_listings_and_the_reset_are_one_statement_each(db_session):
    assert_statements(
        capture(db_session, lambda: q.completed_files_with_unpredicted_speakers(db_session))
    )
    assert_statements(capture(db_session, lambda: q.completed_files_with_speakers(db_session)))
    assert_statements(
        capture(
            db_session,
            lambda: q.reset_predicted_attributes(db_session, select(MediaFile.id), [1, 2]),
        ),
    )
