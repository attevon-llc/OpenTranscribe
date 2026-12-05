"""v474 migration + detection-arm consistency (``chat_message_source``, issue #1213).

The first two tests are static. The rest run the revision's real SQL in a PRIVATE scratch
database (precedent: ``test_v472_migration_consistency.py``) and take the suite DDL lock
EXCLUSIVE; they need Postgres and run in the wave, never in a lane.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.models.chat import ChatMessage
from app.models.chat import ChatMessageSource
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v474_add_chat_message_source"
DOWN_REVISION = "v472_add_audit_outbox_line_written"

_V472_TABLES = (
    "CREATE TABLE media_file (id SERIAL PRIMARY KEY, uuid UUID NOT NULL UNIQUE);"
    "CREATE TABLE chat_message (id BIGSERIAL PRIMARY KEY, content TEXT NOT NULL, "
    "reasoning_content TEXT, citations JSONB);"
)


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_models_declare_what_the_revision_creates():
    module = load_revision_module(REVISION)
    for name in (
        "uq_chat_message_source_message_file",
        "ix_chat_message_source_file",
        "ix_chat_message_source_orphan",
        "ck_chat_message_source_state",
    ):
        assert name in module.UPGRADE_SQL
    source = cast(Table, ChatMessageSource.__table__)
    message = cast(Table, ChatMessage.__table__)
    assert {i.name for i in source.indexes} == {
        "ix_chat_message_source_file",
        "ix_chat_message_source_orphan",
    }
    [file_fk] = source.columns["media_file_id"].foreign_keys
    [message_fk] = source.columns["message_id"].foreign_keys
    assert file_fk.ondelete == "SET NULL"
    assert message_fk.ondelete == "CASCADE"
    assert message.columns["source_state"].nullable is True
    assert "ck_chat_message_source_state" in {c.name for c in message.constraints}
    assert "clerk" not in module.UPGRADE_SQL.lower()
    assert "stripe" not in module.UPGRADE_SQL.lower()


def test_detection_arm_returns_v474_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_backfills_cited_files_only_and_is_idempotent():
    module = load_revision_module(REVISION)
    live, gone = str(uuid_pkg.uuid4()), str(uuid_pkg.uuid4())
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v474") as conn:
            conn.execute(text(_V472_TABLES))
            conn.execute(
                text("INSERT INTO media_file (uuid) VALUES (CAST(:u AS uuid))"), {"u": live}
            )
            citations = (
                f'[{{"file_uuid": "{live}"}}, {{"file_uuid": "{live}"}}, '
                f'{{"file_uuid": "{gone}"}}, {{"file_uuid": "not-a-uuid"}}, {{"snippet": "x"}}]'
            )
            conn.execute(
                text(
                    "INSERT INTO chat_message (content, citations) VALUES ('a', CAST(:c AS jsonb))"
                ),
                {"c": citations},
            )
            conn.execute(text("INSERT INTO chat_message (content, citations) VALUES ('b', NULL)"))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            rows = conn.execute(
                text("SELECT message_id, media_file_id, cited FROM chat_message_source")
            ).all()
            assert [(r.media_file_id, r.cited) for r in rows] == [(1, True)]


def test_the_check_rejects_an_unknown_state():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v474") as conn:
            conn.execute(text(_V472_TABLES))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text("INSERT INTO chat_message (content) VALUES ('a')"))
            conn.execute(text("UPDATE chat_message SET source_state = 'withdrawn'"))
            with pytest.raises(IntegrityError, match="ck_chat_message_source_state"):
                with conn.begin_nested():
                    conn.execute(text("UPDATE chat_message SET source_state = 'hidden'"))


def test_the_downgrade_drops_everything_and_is_repeatable():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v474") as conn:
            conn.execute(text(_V472_TABLES))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))

            assert "chat_message_source" not in inspect(conn).get_table_names()
            columns = {c["name"] for c in inspect(conn).get_columns("chat_message")}
            assert not columns & {"source_state", "source_state_at"}
