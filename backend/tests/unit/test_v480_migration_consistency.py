"""v480 migration + detection-arm consistency (live sessions, issue #69).

The first tests are static. The last runs the revision's real ``upgrade()`` / ``downgrade()`` in a
PRIVATE scratch database (precedent: ``test_v479_migration_consistency.py``) and takes the suite
DDL lock EXCLUSIVE; it needs Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import CheckConstraint
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.models import live_session as model
from app.models.media import MediaFile
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

pytestmark = pytest.mark.unit

REVISION = "v480_add_live_sessions"
DOWN_REVISION = "v479_add_voiceprint_upgrade"

_TABLES = (model.LiveSession, model.LiveSessionCheckpoint)

_PREREQUISITES = """
CREATE TABLE "user" (id SERIAL PRIMARY KEY);
CREATE TABLE organization (id SERIAL PRIMARY KEY);
CREATE TABLE media_file (id SERIAL PRIMARY KEY);
INSERT INTO "user" DEFAULT VALUES;
INSERT INTO organization DEFAULT VALUES;
INSERT INTO media_file DEFAULT VALUES;
INSERT INTO media_file DEFAULT VALUES;
"""


def _apply(conn, fn) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def _flat(sql: str) -> str:
    return sql.replace(" ", "").replace("\n", "")


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_models_declare_what_the_revision_creates():
    module = load_revision_module(REVISION)
    sql = module.UPGRADE_SQL
    flat = _flat(sql)
    for cls in _TABLES:
        table = cast(Table, cls.__table__)
        assert f"CREATETABLEIFNOTEXISTS{table.name}" in flat
        for index in table.indexes:
            assert f"INDEXIFNOTEXISTS{index.name}" in flat, index.name
        for constraint in table.constraints:
            if constraint.name:
                assert constraint.name in sql, constraint.name
        for column in table.columns:
            assert column.name in sql, f"{table.name}.{column.name}"
    assert "live" in cast(Table, MediaFile.__table__).columns
    for name in ("ck_live_session_values",):
        constraint = next(
            c for c in cast(Table, model.LiveSession.__table__).constraints if c.name == name
        )
        assert isinstance(constraint, CheckConstraint)
        assert _flat(str(constraint.sqltext)) in flat, name


def test_the_revision_builds_no_media_file_index_itself():
    """The live-file index is built CONCURRENTLY by the runner after the upgrade (v463's way)."""
    assert (
        "CREATE INDEX IF NOT EXISTS ix_media_file_live"
        not in load_revision_module(REVISION).UPGRADE_SQL
    )


def test_the_spec_is_the_partial_concurrent_index_the_model_declares():
    from app.db.live_indexes import LIVE_FILES

    assert LIVE_FILES.create_sql() == (
        "CREATE INDEX CONCURRENTLY ix_media_file_live ON media_file (id) WHERE live"
    )
    names = {i.name for i in cast(Table, MediaFile.__table__).indexes}
    assert LIVE_FILES.name in names


def test_the_state_and_engine_checks_carry_exactly_the_models_vocabularies():
    sql = load_revision_module(REVISION).UPGRADE_SQL
    for column, values in (("state", model.STATES), ("engine_resolved", model.ENGINES)):
        literal = f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"
        assert literal in " ".join(sql.split()), literal


def test_every_foreign_key_column_leads_an_index():
    """A cascade from a parent must not scan the table (rules/database.md)."""
    for cls in _TABLES:
        table = cast(Table, cls.__table__)
        led = {list(index.columns)[0].name for index in table.indexes if len(index.columns)}
        for constraint in table.constraints:
            columns = list(getattr(constraint, "columns", []))
            if columns and constraint.__class__.__name__ in ("UniqueConstraint",):
                led.add(columns[0].name)
        led |= {c.name for c in table.columns if c.unique}
        foreign = {fk.parent.name for fk in table.foreign_keys}
        assert foreign, f"control: {table.name} has foreign keys"
        assert foreign <= led, f"{table.name}: no leading index on {sorted(foreign - led)}"


def test_detection_arm_returns_v480_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def _file(conn) -> None:
    conn.execute(text("INSERT INTO media_file DEFAULT VALUES"))


def _session(conn, **values) -> None:
    params = {"file": 1, "state": "minted", "engine": "parakeet", "seq": 0, **values}
    conn.execute(
        text(
            "INSERT INTO live_session (uuid, media_file_id, user_id, engine_id, state, language, "
            "engine_requested, engine_resolved, checkpoint_seq) VALUES (gen_random_uuid(), :file, "
            "1, 'e', :state, 'en', 'auto', :engine, :seq)"
        ),
        params,
    )


def _rejects(conn, fn, *args, **kwargs) -> None:
    with pytest.raises(IntegrityError), conn.begin_nested():
        fn(conn, *args, **kwargs)


def test_the_checks_the_cascades_and_the_repeatable_downgrade():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v480") as conn:
            conn.execute(text(_PREREQUISITES))
            _apply(conn, module.upgrade)
            _apply(conn, module.upgrade)  # idempotent

            assert conn.execute(text("SELECT live FROM media_file WHERE id = 1")).scalar() is False

            _session(conn)
            _rejects(conn, _session)  # one session per file
            _rejects(conn, _session, file=2, state="nope")
            _rejects(conn, _session, file=2, engine="made_up")
            _rejects(conn, _session, file=2, seq=-1)
            for state in model.STATES:
                conn.execute(text("DELETE FROM live_session"))
                _session(conn, state=state)

            conn.execute(
                text(
                    "INSERT INTO live_session_checkpoint (live_session_id, seq, payload) "
                    "SELECT id, 1, '{}'::jsonb FROM live_session"
                )
            )
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.execute(
                    text(
                        "INSERT INTO live_session_checkpoint (live_session_id, seq, payload) "
                        "SELECT id, 1, '{}'::jsonb FROM live_session"
                    )
                )

            conn.execute(text("DELETE FROM media_file WHERE id = 1"))
            for table in ("live_session", "live_session_checkpoint"):
                assert conn.execute(text(f"SELECT count(*) FROM {table}")).scalar() == 0

            _apply(conn, module.downgrade)
            _apply(conn, module.downgrade)
            tables = set(inspect(conn).get_table_names())
            assert not {"live_session", "live_session_checkpoint"} & tables
            assert "live" not in {c["name"] for c in inspect(conn).get_columns("media_file")}
