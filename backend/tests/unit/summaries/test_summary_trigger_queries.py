"""The read behind the summarize trigger: the row for an id, served by the primary key."""

from __future__ import annotations

import pytest
from app_plan import capture
from fixtures.availability_index_world import make_media_file

from app.services.summaries import summary_trigger_queries as q
from tests.unit.tags._plans import assert_indexed

pytestmark = pytest.mark.unit


def test_it_returns_the_file_of_the_id_and_none_for_another(db_session, normal_user):
    media_file = make_media_file(db_session, normal_user)

    file_id = media_file.id

    assert q.media_file_by_id(db_session, file_id) is media_file
    assert q.media_file_by_id(db_session, file_id + 1_000_000) is None


def test_it_is_one_statement_served_by_the_primary_key(db_session, normal_user):
    media_file = make_media_file(db_session, normal_user)
    db_session.expire_all()  # db.get reads the identity map first; force the statement

    statements = assert_indexed(
        db_session, capture(db_session, lambda: q.media_file_by_id(db_session, media_file.id))
    )

    assert len(statements) == 1
