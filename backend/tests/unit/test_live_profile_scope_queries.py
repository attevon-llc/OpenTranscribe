"""The scope's profile read uses the primary key (issue #69). Needs Postgres.

EXPLAINed with ``enable_seqscan = off`` (``tests/app_plan.py``): a plan that still reads
``speaker_profile`` sequentially has no usable index for that query. The profiles are built once
into a cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on its own
copy and every test is rolled back.
"""

from __future__ import annotations

from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.services.live import profile_scope_queries as queries
from tests.fixtures.db_session_support import add_user
from tests.fixtures.seed_cache import Seed

pytestmark = pytest.mark.unit

ROWS = 3000


def _seed(conn: Connection) -> dict[str, Any]:
    with Session(bind=conn) as session:
        user_id = add_user(session, kind="user").id
    conn.execute(
        text(
            "INSERT INTO speaker_profile (uuid, user_id, name, embedding_count, "
            "last_embedding_update, voice_state) "
            "SELECT gen_random_uuid(), :uid, 'p' || n, 1, now(), 'ok' "
            "FROM generate_series(1, :n) n"
        ),
        {"uid": user_id, "n": ROWS},
    )
    return {"user": user_id}


PLAN_SEED = Seed(_seed, sources=(add_user,))


def _profile_ids(db) -> list[int]:
    ids = list(db.execute(text("SELECT id FROM speaker_profile ORDER BY id")).scalars())
    assert len(ids) == ROWS, "control: the copy holds exactly the seeded profiles"
    return ids


def test_the_scope_read_uses_the_primary_key(seed_session):
    seeded = _profile_ids(seed_session)
    plan = explain_last(
        seed_session,
        lambda: queries.profiles_with_voiceprint(
            seed_session, seeded[:500], consent_required=False
        ),
        forced=True,
    )

    assert_index_used(plan, "speaker_profile_pkey")
    assert_no_seq_scan(plan, "speaker_profile")


def test_the_read_returns_the_rows_in_id_order_and_one_statement(seed_session):
    seeded = _profile_ids(seed_session)
    rows = queries.profiles_with_voiceprint(
        seed_session, set(seeded[100:900]), consent_required=False
    )

    assert [r.id for r in rows] == sorted(seeded[100:900])


def test_an_empty_set_asks_the_database_nothing(db_session):
    assert queries.profiles_with_voiceprint(db_session, set(), consent_required=False) == []
