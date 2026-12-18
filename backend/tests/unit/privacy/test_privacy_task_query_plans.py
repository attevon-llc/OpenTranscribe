"""The privacy tasks' statements: keyed reads use an index; the voiceprint candidate read is a keyset page.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy import true

from app.services.privacy import erasure_task_queries as erasure_q
from app.services.privacy import voiceprint_retention_queries as retention_q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


_CUTOFF = datetime(2020, 1, 1, tzinfo=UTC)
_UUID = "00000000-0000-0000-0000-000000000001"


def test_the_erasure_probes_are_keyed(db_session):
    assert_indexed(db_session, lambda: erasure_q.user_exists(db_session, 1, _UUID))
    assert_indexed(db_session, lambda: erasure_q.organization_exists(db_session, 1, _UUID))
    assert_indexed(db_session, lambda: erasure_q.ledger_entry_by_id(db_session, 1))


@pytest.mark.parametrize("count", [1, 200])
def test_the_speakers_of_a_page_are_one_statement(db_session, count):
    ids = list(range(1, count + 1))
    assert_indexed(db_session, lambda: retention_q.speaker_files_by_uuid(db_session, ids))


def test_the_candidate_page_and_stale_profiles_are_one_statement_each(db_session):
    assert_statements(
        db_session,
        lambda: retention_q.candidate_page(db_session, _CUTOFF, 100, (_CUTOFF, 5), true()),
    )
    assert_statements(
        db_session, lambda: retention_q.stale_profile_uuids(db_session, _CUTOFF, [1, 2])
    )
