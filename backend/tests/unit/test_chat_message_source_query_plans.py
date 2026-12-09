"""The ``chat_message_source`` queries use the index each was given (issue #1213).

Run with ``enable_seqscan = off`` (precedent: ``test_scrub_chat_citations_probe.py``), so the
plan shows whether the named index CAN serve the query; a test table is too small for the
planner to prefer it on cost. Needs the migrated Postgres: wave suite.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text


def _plan(db_session, sql: str, params: dict) -> str:
    conn = db_session.connection()
    conn.execute(text("SET LOCAL enable_seqscan = off"))
    return "\n".join(r[0] for r in conn.execute(text("EXPLAIN " + sql), params))


def test_the_destroy_lookup_uses_the_file_index(db_session):
    plan = _plan(
        db_session,
        "SELECT message_id FROM chat_message_source "
        "WHERE media_file_id = ANY(CAST(:ids AS integer[]))",
        {"ids": [1, 2]},
    )
    assert "ix_chat_message_source_file" in plan, plan


def test_the_sweep_uses_the_orphan_index(db_session):
    plan = _plan(
        db_session,
        "SELECT message_id FROM chat_message_source WHERE media_file_id IS NULL",
        {},
    )
    assert "ix_chat_message_source_orphan" in plan, plan


@pytest.fixture
def many_sources(db_session, normal_user):
    """Two thousand answers citing one recording, ANALYZEd inside the test's transaction.

    With the table at a row or two (a shared stack's), every index costs the same and the planner
    may scan the file index and filter on the message; seeded this way the message is the
    selective key, as it is on a real deployment.
    """
    file_id = db_session.execute(
        text(
            "INSERT INTO media_file (uuid, user_id, filename, storage_path, file_size, "
            "content_type) VALUES (gen_random_uuid(), :u, 'plan.wav', 'plan/' || "
            "gen_random_uuid(), 1, 'audio/wav') RETURNING id"
        ),
        {"u": normal_user.id},
    ).scalar_one()
    conversation_id = db_session.execute(
        text(
            "INSERT INTO chat_conversation (uuid, user_id, title) "
            "VALUES (gen_random_uuid(), :u, 'plan') RETURNING id"
        ),
        {"u": normal_user.id},
    ).scalar_one()
    db_session.execute(
        text(
            "WITH m AS (INSERT INTO chat_message (uuid, conversation_id, role, content) "
            "SELECT gen_random_uuid(), :c, 'assistant', 'a' FROM generate_series(1, 2000) "
            "RETURNING id) "
            "INSERT INTO chat_message_source (message_id, media_file_id, cited) "
            "SELECT id, :f, true FROM m"
        ),
        {"c": conversation_id, "f": file_id},
    )
    db_session.execute(text("ANALYZE chat_message_source"))
    db_session.execute(text("ANALYZE media_file"))


def test_the_read_path_uses_the_by_message_unique_index(db_session, many_sources):
    plan = _plan(
        db_session,
        "SELECT DISTINCT s.message_id FROM chat_message_source s "
        "JOIN media_file f ON f.id = s.media_file_id "
        "WHERE s.message_id = ANY(CAST(:ids AS bigint[])) AND f.is_quarantined",
        {"ids": [1, 2]},
    )
    assert "uq_chat_message_source_message_file" in plan, plan
    assert "Seq Scan on chat_message_source" not in plan, plan
