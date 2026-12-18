"""The storage recovery backfills read their candidates in one statement each.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

import pytest
from app_plan import capture
from sqlalchemy import true

from app.services.storage import recovery_queries as q
from app.services.storage.storage_recovery_service import apply_metadata_matches
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.plan_asserts import assert_statements
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_the_backfill_scans_are_one_statement_each(db_session):
    assert_statements(
        capture(db_session, lambda: q.user_files_with_duration(db_session, 1, true()))
    )
    assert_statements(
        capture(db_session, lambda: q.duration_overwrite_rows(db_session, 1, 2.0, true()))
    )
    assert_statements(
        capture(db_session, lambda: q.duration_overwrite_rows(db_session, None, 2.0, true()))
    )


def test_the_stored_path_scan_is_one_statement(db_session):
    assert_statements(capture(db_session, lambda: q.stored_paths(db_session)))


def test_files_by_ids_uses_the_primary_key(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.files_by_ids(db_session, [1, 2])))


def test_applying_metadata_matches_reads_its_files_in_one_statement(db_session):
    """Red before: one ``SELECT ... WHERE media_file.id = ?`` per matched file."""
    owner = make_user(db_session, "recovery")
    files = [make_file(db_session, owner) for _ in range(3)]
    matches = {f.id: {"title": f"t{f.id}", "source_url": "https://x/y"} for f in files}

    statements = capture(db_session, lambda: apply_metadata_matches(db_session, matches))

    reads = [s for s in statements if s.statement.lstrip().startswith("SELECT")]
    assert len(reads) == 1
    assert {f.title for f in files} == {f"t{f.id}" for f in files}
