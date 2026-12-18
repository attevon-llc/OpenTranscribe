"""The stage-record queries use their indexes (issue #1171). Needs Postgres.

Each repository call is captured, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads ``pipeline_stage_record`` sequentially has no
usable index for that query. The table is seeded so the planner has more than one page to weigh:
once, into a cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on its
own copy and every test is rolled back.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import explain_last
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.services.transcription import pipeline_timing_queries as q
from tests.fixtures.db_session_support import add_user
from tests.fixtures.seed_cache import Seed

pytestmark = pytest.mark.unit


def _seed(conn: Connection) -> dict[str, Any]:
    with Session(bind=conn) as session:
        mf = MediaFile(
            uuid=uuid_pkg.uuid4(),
            user_id=add_user(session, kind="user").id,
            filename="plan.mp3",
            storage_path=f"plan/{uuid_pkg.uuid4()}.mp3",
            file_size=1,
            content_type="audio/mpeg",
        )
        session.add(mf)
        session.commit()
        file_id = int(mf.id)
    conn.execute(
        text(
            "INSERT INTO pipeline_stage_record (uuid, task_id, file_id, stage, source, "
            "started_at, duration_ms, outcome) "
            "SELECT gen_random_uuid(), 't' || (n % 50), :fid, 'asr', 'python', "
            "now() + n * interval '1 second', n, 'success' FROM generate_series(1, 2000) n"
        ),
        {"fid": file_id},
    )
    return {"file": file_id}


#: Built once per schema and recipe, copied per module (``fixtures/seed_cache.py``).
PLAN_SEED = Seed(_seed, sources=(add_user,))


def test_the_waterfall_uses_the_file_started_index(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: q.stage_waterfall_page(
            seed_session, seed_handle["file"], after=(datetime.now(UTC), 1), limit=50
        ),
        forced=True,
    )

    assert_index_used(plan, "ix_pipeline_stage_record_file_started")
    assert_no_seq_scan(plan, "pipeline_stage_record")
    assert_no_sort(plan)


def test_the_first_waterfall_page_uses_the_index_too(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: q.stage_waterfall_page(seed_session, seed_handle["file"], after=None, limit=50),
        forced=True,
    )

    assert_index_used(plan, "ix_pipeline_stage_record_file_started")
    assert_no_sort(plan)
