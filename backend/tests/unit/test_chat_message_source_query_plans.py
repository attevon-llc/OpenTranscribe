"""The ``chat_message_source`` queries use the index each was given (issue #1213).

Run with ``enable_seqscan = off`` (``tests/app_plan.py``; precedent:
``test_scrub_chat_citations_probe.py``), so the plan shows whether the named index CAN serve the
query; a test table is too small for the planner to prefer it on cost. The world is built once
into a cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on its own
copy and every test is rolled back. Needs the migrated Postgres: wave suite.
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

from tests.db_session_support import add_user
from tests.fixtures.seed_cache import Seed

pytestmark = pytest.mark.unit


def _plan(db, sql: str, params: dict) -> dict[str, Any]:
    plan: dict[str, Any] = explain_last(db, lambda: db.execute(text(sql), params), forced=True)
    return plan


def _seed(conn: Connection) -> dict[str, Any]:
    """Two thousand answers citing one recording.

    With the table at a row or two, every index costs the same and the planner may scan the file
    index and filter on the message; seeded this way (and analysed by the cache) the message is
    the selective key, as it is on a real deployment.
    """
    with Session(bind=conn) as session:
        user_id = add_user(session, kind="user").id
    file_id = conn.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type) VALUES (gen_random_uuid(), :u, 'plan.wav', 'plan/' || "
            "gen_random_uuid(), 1, 'audio/wav') RETURNING id"
        ),
        {"u": user_id},
    ).scalar_one()
    conversation_id = conn.execute(
        text(
            "INSERT INTO chat_conversation (uuid, user_id, title) "
            "VALUES (gen_random_uuid(), :u, 'plan') RETURNING id"
        ),
        {"u": user_id},
    ).scalar_one()
    conn.execute(
        text(
            "WITH m AS (INSERT INTO chat_message (uuid, conversation_id, role, content) "
            "SELECT gen_random_uuid(), :c, 'assistant', 'a' FROM generate_series(1, 2000) "
            "RETURNING id) "
            "INSERT INTO chat_message_source (message_id, media_file_id, cited) "
            "SELECT id, :f, true FROM m"
        ),
        {"c": conversation_id, "f": file_id},
    )
    return {"user": user_id, "file": file_id}


PLAN_SEED = Seed(_seed, sources=(add_user,))


def test_the_destroy_lookup_uses_the_file_index(db_session):
    plan = _plan(
        db_session,
        "SELECT message_id FROM chat_message_source "
        "WHERE media_file_id = ANY(CAST(:ids AS integer[]))",
        {"ids": [1, 2]},
    )
    assert_index_used(plan, "ix_chat_message_source_file")


def test_the_sweep_uses_the_orphan_index(db_session):
    plan = _plan(
        db_session,
        "SELECT message_id FROM chat_message_source WHERE media_file_id IS NULL",
        {},
    )
    assert_index_used(plan, "ix_chat_message_source_orphan")


def test_the_read_path_uses_the_by_message_unique_index(seed_session):
    plan = _plan(
        seed_session,
        "SELECT DISTINCT s.message_id FROM chat_message_source s "
        "JOIN media_file f ON f.id = s.media_file_id "
        "WHERE s.message_id = ANY(CAST(:ids AS bigint[])) AND f.is_quarantined",
        {"ids": [1, 2]},
    )
    assert_index_used(plan, "uq_chat_message_source_message_file")
    assert_no_seq_scan(plan, "chat_message_source")
