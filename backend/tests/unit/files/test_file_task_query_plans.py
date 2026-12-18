"""Every statement of ``file_task_queries`` is served by an index, or is a counted maintenance scan.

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

from app.services.files import file_task_queries as q

pytestmark = pytest.mark.unit


def assert_indexed(db, call: Callable[[], Any], statements: int = 1) -> None:
    captured = capture(db, call)
    assert len(captured) == statements
    for statement in captured:
        assert_no_seq_scan(app_explain(db, statement, forced=True))


def assert_statements(db, call: Callable[[], Any], statements: int = 1) -> None:
    """For a maintenance scan with no key to index: only the statement count is pinned."""
    assert len(capture(db, call)) == statements


_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_keyed_reads_and_writes_use_an_index(db_session):
    assert_indexed(
        db_session, lambda: q.file_id_for_uuid(db_session, "00000000-0000-0000-0000-000000000001")
    )
    assert_indexed(db_session, lambda: q.lock_pending_file(db_session, 1))
    assert_indexed(db_session, lambda: q.file_with_speakers(db_session, 1), statements=1)
    assert_indexed(db_session, lambda: q.set_imohashes(db_session, {1: "a", 2: "b"}))


def test_download_source_uses_an_index(db_session):
    assert_indexed(db_session, lambda: q.download_source(db_session, 1, include_quarantined=False))


def test_the_keyset_fingerprint_page_uses_an_index(db_session):
    assert_indexed(db_session, lambda: q.fingerprint_page(db_session, 0, 101))


def test_maintenance_scans_are_one_statement_each(db_session):
    assert_statements(db_session, lambda: q.pending_uploads_before(db_session, _NOW))
    assert_statements(db_session, lambda: q.fingerprintable_count(db_session))
    assert_statements(
        db_session, lambda: q.expired_file_candidates(db_session, ["completed"], _NOW, true())
    )
