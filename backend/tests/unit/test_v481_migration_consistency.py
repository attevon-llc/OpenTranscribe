"""v481 (model licence acceptance) migration, model and detection-arm consistency.

The first tests are static; the last two run the revision's real ``upgrade()`` / ``downgrade()``
in a private scratch database and need Postgres (``scripts/run-backend-tests.sh --throwaway-db``).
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
from app.models import model_licence_acceptance as model
from app.services.local_models import licence_acceptance as service
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection

REVISION = "v481_add_model_licence_acceptance"
DOWN_REVISION = "v479_add_voiceprint_upgrade"
SHA = "a" * 64


def _flat(sql: str) -> str:
    return sql.replace(" ", "").replace("\n", "")


def _apply(conn, fn) -> None:
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_model_declares_what_the_revision_creates():
    sql = load_revision_module(REVISION).UPGRADE_SQL
    table = cast(Table, model.ModelLicenceAcceptance.__table__)
    assert f"CREATETABLEIFNOTEXISTS{table.name}" in _flat(sql)
    for index in table.indexes:
        assert f"INDEXIFNOTEXISTS{index.name}" in _flat(sql), index.name
    for column in table.columns:
        assert column.name in sql, column.name
    for constraint in table.constraints:
        if isinstance(constraint, CheckConstraint):
            assert constraint.name in sql
            assert _flat(str(constraint.sqltext)) in _flat(sql), constraint.name


def test_the_method_vocabulary_is_the_models_and_the_revisions():
    assert tuple(service.METHODS) == model.METHODS
    sql = load_revision_module(REVISION).UPGRADE_SQL
    for method in model.METHODS:
        assert f"'{method}'" in sql


def test_detection_arm_returns_v481_or_later_on_current_schema(db_session):
    from tests.unit._migration_detection import assert_detected_at_or_after

    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def _insert(conn, **over) -> None:
    row = {
        "model": "m",
        "sha": SHA,
        "line": "b" * 64,
        "kind": "os_user",
        "user": None,
        "method": "flag",
    }
    row.update(over)
    conn.execute(
        text(
            "INSERT INTO model_licence_acceptance (uuid, model_id, licence_id, licence_sha256, "
            "accepted_at, accepted_by_kind, accepted_by_user_uuid, method, tool_version, "
            "line_sha256) VALUES (gen_random_uuid(), :model, 'lic', :sha, now(), :kind, "
            "CAST(:user AS uuid), :method, '0.8.0', :line)"
        ),
        row,
    )


def _rejects(conn, **over) -> None:
    with pytest.raises(IntegrityError), conn.begin_nested():
        _insert(conn, **over)


def test_the_checks_the_unique_line_and_the_repeatable_downgrade():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v481") as conn:
            _apply(conn, module.upgrade)
            _apply(conn, module.upgrade)  # idempotent
            _insert(conn)
            _rejects(conn)  # the same line twice
            _rejects(conn, line="c" * 64, sha="not-hex")
            _rejects(conn, line="c" * 64, method="telepathy")
            _rejects(conn, line="c" * 64, kind="app_user")  # an app user needs a uuid
            _rejects(
                conn, line="c" * 64, user="00000000-0000-0000-0000-000000000001"
            )  # an os user has none
            _insert(
                conn,
                line="d" * 64,
                kind="app_user",
                user="00000000-0000-0000-0000-000000000001",
            )
            _apply(conn, module.downgrade)
            _apply(conn, module.downgrade)
            assert "model_licence_acceptance" not in inspect(conn).get_table_names()
