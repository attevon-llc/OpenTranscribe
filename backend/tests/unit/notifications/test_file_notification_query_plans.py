"""``get_media_file`` is served by the media_file primary key. Needs Postgres."""

from __future__ import annotations

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.services.notifications.file_notification_queries import get_media_file

pytestmark = pytest.mark.unit


def test_the_notification_file_lookup_reads_the_primary_key(db_session):
    plan = explain_last(db_session, lambda: get_media_file(db_session, 1), forced=True)

    assert_index_used(plan, "media_file_pkey")
    assert_no_seq_scan(plan, "media_file")
