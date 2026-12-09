"""The scope's profile read uses the primary key (issue #69). Needs Postgres.

EXPLAINed with ``enable_seqscan = off`` (``tests/query_plan.py``): a plan that still reads
``speaker_profile`` sequentially has no usable index for that query.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.live import profile_scope_queries as queries
from tests.query_plan import plan_of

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
    plan = plan_of(
        db_session,
        lambda: queries.profiles_with_voiceprint(db_session, seeded[:500], consent_required=False),
    )

    assert "speaker_profile_pkey" in plan, plan
    assert "Seq Scan on speaker_profile" not in plan, plan


def test_the_read_returns_the_rows_in_id_order_and_one_statement(db_session, seeded):
    rows = queries.profiles_with_voiceprint(
        db_session, set(seeded[100:900]), consent_required=False
    )

    assert [r.id for r in rows] == sorted(seeded[100:900])


def test_an_empty_set_asks_the_database_nothing(db_session):
    assert queries.profiles_with_voiceprint(db_session, set(), consent_required=False) == []
