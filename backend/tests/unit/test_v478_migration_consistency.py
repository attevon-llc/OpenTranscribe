"""v478 migration + detection-arm consistency (pipeline stage records, issue #1171).

The first two tests are static. The rest run the revision's real ``upgrade()`` / ``downgrade()``
in a PRIVATE scratch database (precedent: ``test_v477_migration_consistency.py``) and take the
suite DDL lock EXCLUSIVE; they need Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db.base import engine as shared_engine
from app.models import pipeline_stage_record as model
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v478_add_pipeline_stage_record"
DOWN_REVISION = "v477_add_search_tenant_move_runs"

_PREREQUISITES = """
CREATE TABLE media_file (id SERIAL PRIMARY KEY);
INSERT INTO media_file DEFAULT VALUES;
"""

_ROW = (
    "INSERT INTO pipeline_stage_record (uuid, task_id, file_id, stage, source, started_at, "
    "duration_ms, outcome, device, audio_seconds, extra) VALUES (gen_random_uuid(), 't', :file, "
    "'asr', :source, now(), :duration, :outcome, :device, :audio, CAST(:extra AS jsonb))"
)


def _insert(conn, **values) -> None:
    params = {
        "file": 1,
        "source": "python",
        "duration": 5,
        "outcome": "success",
        "device": None,
        "audio": None,
        "extra": None,
    }
    conn.execute(text(_ROW), {**params, **values})


def _apply(conn, fn) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_declares_what_the_revision_creates():
    module = load_revision_module(REVISION)
    table = cast(Table, model.PipelineStageRecord.__table__)
    sql = module.UPGRADE_SQL
    flat = sql.replace(" ", "").replace("\n", "")
    for index in table.indexes:
        assert index.name in sql
        assert ",".join(c.name for c in index.columns) in flat
    for name in ("source", "outcome", "device"):
        values = getattr(model, name.upper() + "S")
        assert "(" + ",".join(f"'{v}'" for v in values) + ")" in flat, name
    for constraint in table.constraints:
        if constraint.name:
            assert constraint.name in sql
    assert {c.name for c in table.columns} >= {
        "id",
        "uuid",
        "task_id",
        "file_id",
        "stage",
        "source",
        "started_at",
        "duration_ms",
        "outcome",
        "device",
        "audio_seconds",
        "extra",
    }
    assert "ON DELETE CASCADE" in sql


def test_detection_arm_returns_v478_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def test_the_checks_the_cascade_and_the_repeatable_downgrade():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v478") as conn:
            conn.execute(text(_PREREQUISITES))
            _apply(conn, module.upgrade)
            _apply(conn, module.upgrade)  # idempotent
            _insert(conn, device="gpu", audio=12.5, extra='{"a": 1}')
            for bad in (
                {"source": "other"},
                {"outcome": "skipped"},
                {"device": "tpu"},
                {"duration": -1},
                {"audio": 0},
                {"extra": "[1]"},
                {"file": 99},
            ):
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        _insert(conn, **bad)
            conn.execute(text("DELETE FROM media_file WHERE id = 1"))
            assert conn.execute(text("SELECT count(*) FROM pipeline_stage_record")).scalar() == 0
            _apply(conn, module.downgrade)
            _apply(conn, module.downgrade)
            assert "pipeline_stage_record" not in inspect(conn).get_table_names()
