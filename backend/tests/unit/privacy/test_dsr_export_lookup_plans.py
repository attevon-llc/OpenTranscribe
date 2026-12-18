"""The request-link read, the request delete and the export lookup by uuid use an index.

``links_for`` (a page of requests to the objects they link to), ``delete_batch`` (the retention
sweep) and ``get_by_uuid`` (an administrator's link to an export) are each called, every statement
EXPLAINed as the request role with ``enable_seqscan = off`` (``tests/app_plan.py``); a plan that
still scans a table has no usable index. Needs Postgres: ``scripts/test/run-backend-tests.sh
--throwaway-db``.
"""

from __future__ import annotations

import uuid

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture

from app.models.data_subject_request import DataSubjectRequest
from app.services.privacy import dsr_link_queries
from app.services.privacy import dsr_queries
from app.services.privacy import export_queries

pytestmark = pytest.mark.unit


def _indexed_statements(db, call) -> int:
    statements = capture(db, call)
    assert statements, "the call issued no statement"
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, forced=True))
    return len(statements)


def test_links_for_reads_every_linked_table_by_primary_key(db_session):
    requests = [
        DataSubjectRequest(
            privacy_export_id=1,
            erasure_ledger_id=1,
            consent_record_id=1,
            speaker_profile_id=1,
            handled_by_user_id=1,
            requested_by_user_id=2,
        )
    ]

    assert (
        _indexed_statements(db_session, lambda: dsr_link_queries.links_for(db_session, requests))
        == 5
    )


def test_delete_batch_deletes_by_primary_key(db_session):
    assert (
        _indexed_statements(db_session, lambda: dsr_queries.delete_batch(db_session, [1, 2, 3]))
        == 1
    )


def test_get_by_uuid_reads_the_unique_uuid_index(db_session):
    assert (
        _indexed_statements(
            db_session, lambda: export_queries.get_by_uuid(db_session, uuid.uuid4())
        )
        == 1
    )
