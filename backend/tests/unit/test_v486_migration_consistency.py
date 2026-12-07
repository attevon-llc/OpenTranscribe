"""v486 migration + detection-arm consistency (CPU-Whisper cold flag and stored HF token dropped).

Like ``test_v483_migration_consistency`` this EXECUTES the revision's SQL rather than grepping its
source, twice, because the startup runner stamps untracked databases by schema fingerprint and so
re-runs a revision over its own partial output. The statements run inside the test's transaction
and are rolled back, so the shared test database keeps its schema.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module

REVISION = "v486_drop_removed_feature_leftovers"
DOWN_REVISION = "v484_add_media_file_asr_task"

_COLUMN = "cpu_transcribe_worker_cold"
_KEPT_KEY = "transcription.retry_limit"


def _columns(conn) -> dict[str, bool]:
    return {c["name"]: c["nullable"] for c in inspect(conn).get_columns("file_pipeline_timing")}


def _keys(conn) -> set[str]:
    return {row[0] for row in conn.execute(text("SELECT key FROM system_settings"))}


def _put(conn, key: str) -> None:
    conn.execute(
        text("INSERT INTO system_settings (key, value) VALUES (:k, 'x') ON CONFLICT DO NOTHING"),
        {"k": key},
    )


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_and_the_timing_writer_no_longer_know_the_column():
    from app.db.base import Base
    from app.services import pipeline_timing_service

    assert _COLUMN not in Base.metadata.tables["file_pipeline_timing"].columns
    assert _COLUMN not in pipeline_timing_service._CONTEXT_STRING_KEYS


def test_the_key_the_sql_deletes_is_the_one_the_revision_names():
    module = load_revision_module(REVISION)
    assert f"'{module.REMOVED_SETTING_KEY}'" in module.UPGRADE_SQL


def test_the_live_schema_has_no_column(db_session):
    assert _COLUMN not in _columns(db_session.connection())


@pytest.mark.ddl_exclusive
def test_the_upgrade_drops_the_column_and_the_token_and_is_idempotent(db_session):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        assert _COLUMN in _columns(conn)
        _put(conn, module.REMOVED_SETTING_KEY)
        _put(conn, _KEPT_KEY)

        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))

        assert _COLUMN not in _columns(conn)
        keys = _keys(conn)
        assert module.REMOVED_SETTING_KEY not in keys
        assert _KEPT_KEY in keys
    finally:
        db_session.rollback()


@pytest.mark.ddl_exclusive
def test_the_downgrade_restores_an_empty_nullable_column_twice(db_session):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        assert _columns(conn)[_COLUMN] is True
    finally:
        db_session.rollback()


def test_detection_arm_returns_v486_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.ddl_exclusive
@pytest.mark.parametrize("leftover", ["column", "token_row"])
def test_detection_stamps_the_previous_revision_while_either_is_left(db_session, leftover):
    from app.db.migrations import _detect_schema_version

    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        if leftover == "column":
            conn.execute(text(module.DOWNGRADE_SQL))
        else:
            _put(conn, module.REMOVED_SETTING_KEY)
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        db_session.rollback()

    assert detected != REVISION
