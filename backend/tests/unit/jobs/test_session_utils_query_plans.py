"""``app.db.session_utils.get_refreshed_object``: the task paths' re-read of a row by primary key.

Celery task bodies (``services/jobs``, ``tasks/transcription``) re-read a detached ``MediaFile`` or
``Task`` through it. Explained under ``explain_last(..., forced=True)`` (``tests/app_plan.py``): a
plan that still scans the table sequentially has no usable index. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import assert_no_seq_scan
from app_plan import explain_last

from app.db.session_utils import get_refreshed_object
from app.models.media import MediaFile
from tests.fixtures.tag_world import make_file
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def test_a_detached_row_is_re_read_by_its_primary_key(db_session):
    db = db_session
    media = make_file(db, make_user(db, "refresh-plan"))
    db.expunge(media)

    fresh = get_refreshed_object(db, MediaFile, media.id)

    assert fresh is not None and fresh.id == media.id and fresh is not media
    assert get_refreshed_object(db, MediaFile, -1) is None
    plan = explain_last(db, lambda: get_refreshed_object(db, MediaFile, media.id), forced=True)
    assert_no_seq_scan(plan, "media_file")
