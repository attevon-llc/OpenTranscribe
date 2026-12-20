"""v524 migration + detection-arm consistency (a withdrawn chat scope, issue #1213).

Two nullable ``scope_withdrawn_at`` columns (``chat_conversation``, ``chat_project``) and a data
step that lower-cases the recording uuids stored in a scope, so an erasure's exact JSONB match
finds them. The two GIN expression indexes the erasure reads through are built concurrently by the
startup runner (``app.db.chat_indexes``), not by the revision.

The replay test runs on ``ddl_session`` (this module's clone of the migrated template, so a fresh
database has been migrated to head): it downgrades, upgrades twice (the startup runner can re-run
a revision) and checks the columns and the data each time. Needs Postgres.
"""

from __future__ import annotations

import re
import uuid as uuid_pkg

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit.support._migration_detection import assert_detected_at_or_after
from tests.unit.support._migration_detection import load_revision_module

pytestmark = pytest.mark.unit

REVISION = "v524_chat_scope_withdrawn"
DOWN_REVISION = "v504_public_ids_and_list_paging"
TABLES = ("chat_conversation", "chat_project")
UPPER = "019F294E-E5DD-7000-A43C-CE30604F0787"


def _columns(conn) -> set[str]:
    return {
        table
        for table in TABLES
        if conn.execute(
            text(
                "SELECT 1 FROM information_schema.columns WHERE table_name = :t "
                "AND column_name = 'scope_withdrawn_at' AND is_nullable = 'YES' "
                "AND data_type = 'timestamp with time zone'"
            ),
            {"t": table},
        ).scalar()
    }


def _owner(conn) -> int:
    return int(
        conn.execute(
            text(
                'INSERT INTO "user" (email, hashed_password, is_active, is_superuser, '
                "role, auth_type) VALUES (:e, 'x', true, false, 'user', 'local') RETURNING id"
            ),
            {"e": f"v524_{uuid_pkg.uuid4().hex[:8]}@example.com"},
        ).scalar_one()
    )


def test_vendor_neutral_and_idempotent_sql():
    module = load_revision_module(REVISION)
    assert not re.search(r"clerk|stripe", module.__doc__ + module.UPGRADE_SQL, re.IGNORECASE)
    for statement in filter(str.strip, module.UPGRADE_SQL.split(";")):
        if re.search(r"\bADD COLUMN\b", statement):
            assert "IF NOT EXISTS" in statement, statement
    assert "CREATE INDEX" not in module.UPGRADE_SQL, "the runner builds indexes concurrently"


def test_the_data_updates_run_before_either_table_is_altered():
    """ALTER TABLE takes ACCESS EXCLUSIVE until the migration commits; a full-scan UPDATE after it
    would keep chat reads waiting for the whole scan. The updates go first (ROW EXCLUSIVE)."""
    module = load_revision_module(REVISION)
    sql = module.UPGRADE_SQL
    last_update = max(m.start() for m in re.finditer(r"^UPDATE ", sql, re.MULTILINE))
    first_alter = min(m.start() for m in re.finditer(r"^ALTER TABLE ", sql, re.MULTILINE))
    assert last_update < first_alter


def test_a_migrated_database_has_the_columns_and_the_scope_indexes(db_session):
    from app.db.chat_indexes import CHAT_SCOPE_INDEXES

    conn = db_session.connection()
    assert _columns(conn) == set(TABLES)
    live = {
        row[0]: row[1]
        for row in conn.execute(
            text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = ANY(:t)"),
            {"t": list(TABLES)},
        )
    }
    for spec in CHAT_SCOPE_INDEXES:
        assert spec.name in live, f"{spec.name} was not built by the runner"
        assert "USING gin" in live[spec.name]
        assert "file_uuids" in live[spec.name]


def test_the_models_declare_the_columns(db_session):
    from app.models.chat import ChatConversation
    from app.models.chat import ChatProject

    for model in (ChatConversation, ChatProject):
        assert "scope_withdrawn_at" in {c.name for c in model.__table__.columns}


def test_downgrade_then_upgrade_twice_adds_the_columns_and_lower_cases_the_scopes(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    scope = f'{{"file_uuids": ["{UPPER}", "{UPPER.lower()}"], "collection_uuids": ["{UPPER}"]}}'
    conn.execute(text(module.DOWNGRADE_SQL))
    assert _columns(conn) == set()
    owner = _owner(conn)
    conn.execute(
        text(
            "INSERT INTO chat_conversation (uuid, user_id, context) "
            "VALUES (:u, :o, CAST(:c AS jsonb))"
        ),
        {"u": uuid_pkg.uuid4(), "o": owner, "c": scope},
    )
    conn.execute(
        text(
            "INSERT INTO chat_project (uuid, user_id, name, scope) VALUES (:u, :o, 'p', CAST(:c AS jsonb))"
        ),
        {"u": uuid_pkg.uuid4(), "o": owner, "c": scope},
    )

    conn.execute(text(module.UPGRADE_SQL))
    conn.execute(text(module.UPGRADE_SQL))

    assert _columns(conn) == set(TABLES)
    for sql in (
        "SELECT context FROM chat_conversation WHERE context->'file_uuids' ? :l",
        "SELECT scope FROM chat_project WHERE scope->'file_uuids' ? :l",
    ):
        stored = conn.execute(text(sql), {"l": UPPER.lower()}).scalar()
        assert stored["file_uuids"] == [UPPER.lower(), UPPER.lower()]
        # Collections are not matched by an erasure, so their spelling is left as it was.
        assert stored["collection_uuids"] == [UPPER]


def test_a_scope_without_recordings_is_left_alone(ddl_session):
    module = load_revision_module(REVISION)
    conn = ddl_session.connection()
    owner = _owner(conn)
    conn.execute(
        text(
            "INSERT INTO chat_conversation (uuid, user_id, context) VALUES "
            "(:a, :o, NULL), (:b, :o, '{}'), (:c, :o, '{\"file_uuids\": []}')"
        ),
        {"a": uuid_pkg.uuid4(), "b": uuid_pkg.uuid4(), "c": uuid_pkg.uuid4(), "o": owner},
    )
    before = conn.execute(text("SELECT id, context FROM chat_conversation ORDER BY id")).all()

    conn.execute(text(module.UPGRADE_SQL))

    assert conn.execute(text("SELECT id, context FROM chat_conversation ORDER BY id")).all() == (
        before
    )


def test_detection_arm_returns_v524_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_detection_keys_on_the_project_column(ddl_session):
    from app.db.migrations import _detect_schema_version

    conn = ddl_session.connection()
    tables = inspect(conn).get_table_names()
    assert_detected_at_or_after(conn, tables, REVISION)
    conn.execute(text("ALTER TABLE chat_project DROP COLUMN scope_withdrawn_at"))
    # The project column is the last object the revision creates: without it the answer is v504.
    assert _detect_schema_version(conn, tables) == DOWN_REVISION
