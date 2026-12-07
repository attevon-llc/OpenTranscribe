"""v494 migration + detection-arm consistency (``media_file.source_kind``, transcript import #797).

The last test runs the revision's real SQL in a PRIVATE scratch database and takes the suite DDL
lock EXCLUSIVE; it needs Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.db.source_kind_indexes import USER_SOURCE_KIND
from app.models.media import MediaFile
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

pytestmark = pytest.mark.unit

REVISION = "v494_add_media_file_source_kind"
DOWN_REVISION = "v493_add_summary_prompt_template_fields"

_BASE_SQL = """
CREATE TABLE media_file (id SERIAL PRIMARY KEY, user_id int, filename text);
INSERT INTO media_file (user_id, filename) VALUES (1, 'a.mp3'), (1, 'b.mp4');
"""


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_revision_builds_no_index_itself_and_the_spec_matches_the_model():
    """The partial index is built CONCURRENTLY by the runner after the upgrade (v480's way)."""
    assert "CREATE INDEX" not in load_revision_module(REVISION).UPGRADE_SQL
    assert USER_SOURCE_KIND.create_sql() == (
        "CREATE INDEX CONCURRENTLY ix_media_file_user_source_kind "
        "ON media_file (user_id, source_kind) WHERE source_kind IS NOT NULL"
    )
    index = next(
        i for i in cast(Table, MediaFile.__table__).indexes if i.name == USER_SOURCE_KIND.name
    )
    assert [c.name for c in index.columns] == list(USER_SOURCE_KIND.columns)
    assert "source_kind IS NOT NULL" in str(index.dialect_options["postgresql"]["where"])


def test_the_model_declares_the_column_and_the_check_the_revision_creates():
    table = cast(Table, MediaFile.__table__)
    assert table.columns["source_kind"].nullable is True
    assert table.columns["source_kind"].default is None
    model_checks = {c.name for c in table.constraints if c.name}
    assert "ck_media_file_source_kind" in model_checks
    assert "ck_media_file_source_kind" in load_revision_module(REVISION).UPGRADE_SQL


def test_detection_arm_returns_v494_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_upgrade_is_idempotent_keeps_rows_as_uploads_and_checks_the_closed_set():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v494") as conn:
            conn.execute(text(_BASE_SQL))
            conn.execute(text(module.UPGRADE_SQL))
            conn.execute(text(module.UPGRADE_SQL))

            assert conn.execute(text("SELECT source_kind FROM media_file")).scalars().all() == [
                None,
                None,
            ]
            for kind in ("upload", "import", "url", "watch"):
                conn.execute(
                    text("INSERT INTO media_file (user_id, source_kind) VALUES (2, :k)"),
                    {"k": kind},
                )
            with pytest.raises(IntegrityError, match="ck_media_file_source_kind"):
                with conn.begin_nested():
                    conn.execute(
                        text("INSERT INTO media_file (user_id, source_kind) VALUES (2, 'sideload')")
                    )

            conn.execute(text(module.DOWNGRADE_SQL))
            conn.execute(text(module.DOWNGRADE_SQL))
            columns = {c["name"] for c in inspect(conn).get_columns("media_file")}
            assert "source_kind" not in columns
