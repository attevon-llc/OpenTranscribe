"""The ``chat_message_source`` queries use the index each was given (issue #1213).

Run with ``enable_seqscan = off`` (precedent: ``test_scrub_chat_citations_probe.py``), so the
plan shows whether the named index CAN serve the query; a test table is too small for the
planner to prefer it on cost. Needs the migrated Postgres: wave suite.
"""

from __future__ import annotations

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


def test_the_read_path_uses_the_by_message_unique_index(db_session):
    plan = _plan(
        db_session,
        "SELECT DISTINCT s.message_id FROM chat_message_source s "
        "JOIN media_file f ON f.id = s.media_file_id "
        "WHERE s.message_id = ANY(CAST(:ids AS bigint[])) AND f.is_quarantined",
        {"ids": [1, 2]},
    )
    assert "uq_chat_message_source_message_file" in plan, plan
    assert "Seq Scan on chat_message_source" not in plan, plan
