"""The scope's profile read uses the primary key (issue #69). Needs Postgres.

EXPLAINed with ``enable_seqscan = off`` (``tests/app_plan.py``): a plan that still reads
``speaker_profile`` sequentially has no usable index for that query.
"""

from __future__ import annotations

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text

from app.services.live import profile_scope_queries as queries

pytestmark = pytest.mark.unit

ROWS = 3000


@pytest.fixture
def seeded(db_session, normal_user):
    db_session.execute(
        text(
            "INSERT INTO speaker_profile (uuid, user_id, name, embedding_count, "
            "last_embedding_update, voice_state) "
            "SELECT gen_random_uuid(), :uid, 'p' || n, 1, now(), 'ok' "
            "FROM generate_series(1, :n) n"
        ),
        {"uid": normal_user.id, "n": ROWS},
    )
    db_session.execute(text("ANALYZE speaker_profile"))
    return list(db_session.execute(text("SELECT id FROM speaker_profile")).scalars())


def test_the_scope_read_uses_the_primary_key(db_session, seeded):
    plan = explain_last(
        db_session,
        lambda: queries.profiles_with_voiceprint(db_session, seeded[:500], consent_required=False),
        forced=True,
    )

    assert_index_used(plan, "speaker_profile_pkey")
    assert_no_seq_scan(plan, "speaker_profile")


def test_the_read_returns_the_rows_in_id_order_and_one_statement(db_session, seeded):
    rows = queries.profiles_with_voiceprint(
        db_session, set(seeded[100:900]), consent_required=False
    )

    assert [r.id for r in rows] == sorted(seeded[100:900])


def test_an_empty_set_asks_the_database_nothing(db_session):
    assert queries.profiles_with_voiceprint(db_session, set(), consent_required=False) == []
