"""The "my imported transcripts" filter uses the v494 partial index (plan 14, 16.5).

The filter is captured as the gallery builds it, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads ``media_file`` sequentially has no usable
index. The index is built CONCURRENTLY by the runner after the upgrade; here the same definition
is created inside the test's transaction (rolled back). Needs the migrated Postgres.
"""

from __future__ import annotations

import uuid

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text

from app.core.media_origin import SOURCE_KIND_IMPORT
from app.db.source_kind_indexes import USER_SOURCE_KIND
from app.models.media import MediaFile
from app.services.file_list_filters import apply_imported_filter
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit


def _seed_world(db_session):
    """One user with 3000 uploads and 30 imports, so the planner has a real choice."""
    user = make_user(db_session, "imp-plans")
    db_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type, status, source_kind) "
            "SELECT gen_random_uuid(), :user, 'f' || g, 'plan/' || :salt || '/' || g, 1, "
            "'audio/mpeg', 'completed', CASE WHEN g % 100 = 0 THEN :kind END "
            "FROM generate_series(1, 3000) g"
        ),
        {"user": user.id, "salt": uuid.uuid4().hex, "kind": SOURCE_KIND_IMPORT},
    )
    return user


@pytest.fixture
def world(db_session):
    return _seed_world(db_session)


@pytest.fixture
def ddl_world(ddl_session):
    """``world`` in the module's clone, for the test that creates an index."""
    return _seed_world(ddl_session)


def test_the_imported_filter_uses_the_partial_user_source_kind_index(ddl_session, ddl_world):
    ddl_session.execute(
        text(USER_SOURCE_KIND.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
    )
    ddl_session.execute(text("ANALYZE media_file"))

    def run() -> list[int]:
        query = ddl_session.query(MediaFile.id).filter(MediaFile.user_id == ddl_world.id)
        return [row[0] for row in apply_imported_filter(query, True).all()]

    plan = explain_last(ddl_session, run, forced=True)

    assert_index_used(plan, USER_SOURCE_KIND.name)
    assert_no_seq_scan(plan, "media_file")
    assert len(run()) == 30, "control: the filter returns exactly the imported rows"


def test_the_complement_keeps_uploads_whose_source_kind_is_null(db_session, world):
    query = db_session.query(MediaFile.id).filter(MediaFile.user_id == world.id)
    assert len(apply_imported_filter(query, False).all()) == 2970
    assert len(apply_imported_filter(query, None).all()) == 3000
