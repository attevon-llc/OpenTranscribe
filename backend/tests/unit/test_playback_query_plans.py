"""Every playback query uses an index (repo rule: a query-plan test for each). Needs Postgres.

Each repository call is captured as it runs, then EXPLAINed with ``enable_seqscan = off``: a plan
that still reads ``media_file`` sequentially has no usable index for that query.
"""

from __future__ import annotations

import uuid

import pytest

from app.services.playback import queries
from tests.query_plan import plan_of

pytestmark = pytest.mark.unit


def test_the_per_request_access_check_is_one_index_scan_on_the_uuid(db_session):
    plan = plan_of(db_session, lambda: queries.access_row(db_session, uuid.uuid4()))

    assert "Seq Scan on media_file" not in plan, plan
    assert "Index Scan using idx_media_file_uuid on media_file" in plan, plan


def test_the_legacy_rendition_page_is_served_by_an_index(db_session):
    plan = plan_of(db_session, lambda: queries.legacy_rendition_page(db_session, 0, 100))

    assert "Seq Scan on media_file" not in plan, plan


def test_the_profileless_page_walks_the_primary_key(db_session):
    plan = plan_of(db_session, lambda: queries.profileless_page(db_session, 0, 100))

    assert "Seq Scan on media_file" not in plan, plan
    assert "media_file_pkey" in plan, plan


def test_the_pre_render_lookup_is_one_index_scan_on_the_uuid(db_session):
    plan = plan_of(db_session, lambda: queries.pre_render_row(db_session, uuid.uuid4()))

    assert "Seq Scan on media_file" not in plan, plan
    assert "Index Scan using idx_media_file_uuid on media_file" in plan, plan


def test_the_pre_render_page_walks_the_primary_key(db_session):
    plan = plan_of(db_session, lambda: queries.pre_render_page(db_session, 0, 100))

    assert "Seq Scan on media_file" not in plan, plan
    assert "media_file_pkey" in plan, plan
