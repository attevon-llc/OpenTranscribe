"""The stage-record queries use their indexes (issue #1171). Needs Postgres.

Each repository call is captured, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads ``pipeline_stage_record`` sequentially has no
usable index for that query. The table is seeded so the planner has more than one page to weigh.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import explain_last
from sqlalchemy import text

from app.models.media import MediaFile
from app.services import pipeline_timing_queries as q

pytestmark = pytest.mark.unit


@pytest.fixture
def seeded_file(db_session, normal_user):
    mf = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        filename="plan.mp3",
        storage_path=f"plan/{uuid_pkg.uuid4()}.mp3",
        file_size=1,
        content_type="audio/mpeg",
    )
    db_session.add(mf)
    db_session.commit()
    db_session.execute(
        text(
            "INSERT INTO pipeline_stage_record (uuid, task_id, file_id, stage, source, "
            "started_at, duration_ms, outcome) "
            "SELECT gen_random_uuid(), 't' || (n % 50), :fid, 'asr', 'python', "
            "now() + n * interval '1 second', n, 'success' FROM generate_series(1, 2000) n"
        ),
        {"fid": mf.id},
    )
    db_session.execute(text("ANALYZE pipeline_stage_record"))
    return mf


def test_the_waterfall_uses_the_file_started_index(db_session, seeded_file):
    plan = explain_last(
        db_session,
        lambda: q.stage_waterfall_page(
            db_session, seeded_file.id, after=(datetime.now(UTC), 1), limit=50
        ),
        forced=True,
    )

    assert_index_used(plan, "ix_pipeline_stage_record_file_started")
    assert_no_seq_scan(plan, "pipeline_stage_record")
    assert_no_sort(plan)


def test_the_first_waterfall_page_uses_the_index_too(db_session, seeded_file):
    plan = explain_last(
        db_session,
        lambda: q.stage_waterfall_page(db_session, seeded_file.id, after=None, limit=50),
        forced=True,
    )

    assert_index_used(plan, "ix_pipeline_stage_record_file_started")
    assert_no_sort(plan)
