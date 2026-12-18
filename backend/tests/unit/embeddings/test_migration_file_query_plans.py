"""The embedding-migration file counts plan cleanly. Needs Postgres."""

from __future__ import annotations

import pytest
from app_plan import capture

from app.services.embeddings import migration_file_queries as q
from tests.unit.tags._plans import assert_plans_cleanly

pytestmark = pytest.mark.unit


def test_the_migration_counts_plan_cleanly(db_session):
    # Whole-library aggregates for the admin status page: the status filter reads the files
    # table by design, so a forced no-scan plan would only show that.
    for call in (
        lambda: q.completed_file_ids(db_session),
        lambda: q.completed_file_count(db_session),
        lambda: q.attribute_migration_counts(db_session),
    ):
        assert_plans_cleanly(db_session, capture(db_session, call))
