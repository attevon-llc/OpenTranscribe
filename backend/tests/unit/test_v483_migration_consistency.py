"""v483 migration + detection-arm consistency (the speaker-count inputs are dropped).

Like the earlier ``test_v43x`` suites this EXECUTES the revision's SQL rather than grepping its
source, twice, because the startup runner stamps untracked databases by schema fingerprint and so
re-runs a revision over its own partial output. The statements run inside the test's transaction
and are rolled back, so the shared test database keeps its schema.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from sqlalchemy import inspect
from sqlalchemy import text

from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module

REVISION = "v483_drop_speaker_count_inputs"
DOWN_REVISION = "v482_add_media_playback_profile"

_FILE_COLUMNS = {"requested_min_speakers", "requested_max_speakers", "requested_num_speakers"}
_SOURCE_COLUMNS = {"min_speakers", "max_speakers"}
_KEPT_KEY = "transcription_beam_size"


def _columns(conn, table: str) -> set[str]:
    return {c["name"] for c in inspect(conn).get_columns(table)}


def _new_user(conn) -> int:
    return int(
        conn.execute(
            text(
                'INSERT INTO "user" (email, hashed_password, is_active, is_superuser, '
                "role, auth_type) VALUES (:e, 'x', true, false, 'user', 'local') RETURNING id"
            ),
            {"e": f"v483_{uuid_pkg.uuid4().hex[:10]}@example.com"},
        ).scalar()
    )


def _saved_keys(conn, user_id: int) -> set[str]:
    rows = conn.execute(
        text("SELECT setting_key FROM user_setting WHERE user_id = :u"), {"u": user_id}
    )
    return {row[0] for row in rows}


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_models_no_longer_declare_the_columns():
    from app.db.base import Base

    assert not _FILE_COLUMNS & set(Base.metadata.tables["media_file"].columns.keys())
    assert not _SOURCE_COLUMNS & set(Base.metadata.tables["watch_source"].columns.keys())


def test_the_live_schema_has_none_of_the_columns(db_session):
    conn = db_session.connection()
    assert not _FILE_COLUMNS & _columns(conn, "media_file")
    assert not _SOURCE_COLUMNS & _columns(conn, "watch_source")


@pytest.mark.ddl_exclusive
def test_the_upgrade_drops_the_columns_and_the_saved_settings_and_is_idempotent(db_session):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        assert _columns(conn, "media_file") >= _FILE_COLUMNS
        assert _columns(conn, "watch_source") >= _SOURCE_COLUMNS

        user_id = _new_user(conn)
        for key in (*module.SETTING_KEYS, _KEPT_KEY):
            conn.execute(
                text(
                    "INSERT INTO user_setting (user_id, setting_key, setting_value) "
                    "VALUES (:u, :k, '7')"
                ),
                {"u": user_id, "k": key},
            )
        assert len(module.SETTING_KEYS) == 3, "control: all three saved keys are covered"
        for key in module.SETTING_KEYS:
            assert f"'{key}'" in module.UPGRADE_SQL and f"'{key}'" in module.DETECT_SQL
        assert conn.execute(text(module.DETECT_SQL)).scalar() is True

        conn.execute(text(module.UPGRADE_SQL))
        conn.execute(text(module.UPGRADE_SQL))

        assert not _FILE_COLUMNS & _columns(conn, "media_file")
        assert not _SOURCE_COLUMNS & _columns(conn, "watch_source")
        assert _saved_keys(conn, user_id) == {_KEPT_KEY}
        assert conn.execute(text(module.DETECT_SQL)).scalar() is False
    finally:
        db_session.rollback()


@pytest.mark.ddl_exclusive
def test_the_downgrade_restores_empty_nullable_columns_twice(db_session):
    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        conn.execute(text(module.DOWNGRADE_SQL))
        conn.execute(text(module.DOWNGRADE_SQL))
        live = {c["name"]: c["nullable"] for c in inspect(conn).get_columns("media_file")}
        assert all(live[name] for name in _FILE_COLUMNS)
    finally:
        db_session.rollback()


def test_detection_arm_returns_v483_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


@pytest.mark.ddl_exclusive
@pytest.mark.parametrize("leftover", ["file_column", "source_column", "saved_row"])
def test_detection_stamps_v482_while_any_input_is_left(db_session, leftover):
    from app.db.migrations import _detect_schema_version
    from tests.unit._migration_detection import _chain_order

    module = load_revision_module(REVISION)
    conn = db_session.connection()
    try:
        if leftover == "file_column":
            conn.execute(text("ALTER TABLE media_file ADD COLUMN requested_min_speakers INTEGER"))
        elif leftover == "source_column":
            conn.execute(text("ALTER TABLE watch_source ADD COLUMN min_speakers INTEGER"))
        else:
            conn.execute(
                text(
                    "INSERT INTO user_setting (user_id, setting_key, setting_value) "
                    "VALUES (:u, :k, '3')"
                ),
                {"u": _new_user(conn), "k": module.SETTING_KEYS[0]},
            )
        detected = _detect_schema_version(conn, inspect(conn).get_table_names())
    finally:
        db_session.rollback()

    assert detected == DOWN_REVISION
    order = _chain_order()
    assert order.index(DOWN_REVISION) < order.index(REVISION)
