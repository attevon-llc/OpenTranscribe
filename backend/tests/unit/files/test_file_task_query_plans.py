"""Every statement of ``file_task_queries`` is served by an index, or is a counted maintenance scan.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index.
Needs Postgres; every test is rolled back.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime

import pytest
from app_plan import capture
from sqlalchemy import true

from app.services.files import file_task_queries as q
from tests.fixtures.chat_derived_rows import media_file
from tests.fixtures.plan_asserts import assert_indexed
from tests.fixtures.plan_asserts import assert_statements
from tests.fixtures.speaker_cleanup_seams import make_speaker

pytestmark = pytest.mark.unit


_NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_keyed_reads_and_writes_use_an_index(db_session, normal_user):
    assert_indexed(
        db_session,
        capture(
            db_session,
            lambda: q.file_id_for_uuid(db_session, "00000000-0000-0000-0000-000000000001"),
        ),
    )
    assert_indexed(db_session, capture(db_session, lambda: q.lock_pending_file(db_session, 1)))
    assert_indexed(db_session, capture(db_session, lambda: q.file_ref_row(db_session, file_id=1)))
    assert_indexed(
        db_session,
        capture(
            db_session,
            lambda: q.file_ref_row(db_session, file_uuid="00000000-0000-0000-0000-000000000001"),
        ),
    )
    # A file that exists, with two speakers: the speakers load in ONE more statement, not one per
    # row. (File 1 read as one statement only while no file 1 existed, and as two on a deployment.)
    own = media_file(db_session, normal_user)
    make_speaker(db_session, normal_user, own, "SPEAKER_00")
    make_speaker(db_session, normal_user, own, "SPEAKER_01")
    assert_indexed(
        db_session,
        capture(db_session, lambda: q.file_with_speakers(db_session, own.id)),
        statements=2,
    )
    assert_indexed(
        db_session, capture(db_session, lambda: q.set_imohashes(db_session, {1: "a", 2: "b"}))
    )


def test_download_source_uses_an_index(db_session):
    assert_indexed(
        db_session,
        capture(db_session, lambda: q.download_source(db_session, 1, include_quarantined=False)),
    )


def test_the_keyset_fingerprint_page_uses_an_index(db_session):
    assert_indexed(db_session, capture(db_session, lambda: q.fingerprint_page(db_session, 0, 101)))


def test_maintenance_scans_are_one_statement_each(db_session):
    assert_statements(capture(db_session, lambda: q.pending_uploads_before(db_session, _NOW)))
    assert_statements(capture(db_session, lambda: q.fingerprintable_count(db_session)))
    assert_statements(
        capture(
            db_session, lambda: q.expired_file_candidates(db_session, ["completed"], _NOW, true())
        )
    )
