"""v490 migration + detection-arm consistency (per-task LLM assignment, plan section 7.1).

The first tests are static. The last runs the revision's real ``upgrade()`` / ``downgrade()`` in a
PRIVATE scratch database (precedent: ``test_v480_migration_consistency.py``) and takes the suite
DDL lock EXCLUSIVE; it needs Postgres.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import CheckConstraint
from sqlalchemy import Table
from sqlalchemy import inspect
from sqlalchemy import text

from app.core.enums import LLMTask
from app.db.base import engine as shared_engine
from app.models import llm_task_assignment as model
from tests.db_locks import acquire_ddl_lock_exclusive
from tests.unit._migration_detection import assert_detected_at_or_after
from tests.unit._migration_detection import assert_follows_with_single_head
from tests.unit._migration_detection import assert_foreign_keys_lead_an_index
from tests.unit._migration_detection import assert_sql_creates_what_the_table_declares
from tests.unit._migration_detection import load_revision_module
from tests.unit._migration_detection import scratch_connection
from tests.unit.test_v479_migration_consistency import _apply
from tests.unit.test_v479_migration_consistency import _rejects

pytestmark = pytest.mark.unit

REVISION = "v490_add_llm_task_assignment"
DOWN_REVISION = "v486_drop_removed_feature_leftovers"

_PREREQUISITES = """
CREATE TABLE "user" (id SERIAL PRIMARY KEY);
CREATE TABLE user_llm_settings (id SERIAL PRIMARY KEY);
INSERT INTO "user" DEFAULT VALUES;
INSERT INTO "user" DEFAULT VALUES;
INSERT INTO user_llm_settings DEFAULT VALUES;
INSERT INTO user_llm_settings DEFAULT VALUES;
"""


def test_revision_chain_has_one_head():
    assert_follows_with_single_head(REVISION, DOWN_REVISION)


def test_the_revision_creates_everything_the_model_declares():
    assert_sql_creates_what_the_table_declares(
        load_revision_module(REVISION).UPGRADE_SQL, cast(Table, model.LLMTaskAssignment.__table__)
    )


def test_the_check_names_exactly_the_tasks_the_enum_has():
    """The CHECK is a frozen copy of ``LLMTask``: adding a task needs a new revision."""
    sql = " ".join(load_revision_module(REVISION).UPGRADE_SQL.split())
    literal = "task IN (" + ", ".join(f"'{t.value}'" for t in LLMTask) + ")"
    assert literal in sql
    constraint = next(
        c for c in cast(Table, model.LLMTaskAssignment.__table__).constraints
        if c.name == "ck_llm_task_assignment_task"
    )  # fmt: skip
    assert isinstance(constraint, CheckConstraint)
    assert str(constraint.sqltext) == literal


def test_every_foreign_key_column_leads_an_index():
    """The resolver and the cascades from the user and the connection never scan the table."""
    table = cast(Table, model.LLMTaskAssignment.__table__)
    assert {fk.parent.name for fk in table.foreign_keys} == {"user_id", "llm_config_id"}
    assert_foreign_keys_lead_an_index(table)


def test_detection_arm_returns_v490_or_later_on_current_schema(db_session):
    conn = db_session.connection()
    assert_detected_at_or_after(conn, inspect(conn).get_table_names(), REVISION)


def _assign(conn, *, user=1, task="summary", config=1) -> None:
    conn.execute(
        text(
            "INSERT INTO llm_task_assignment (user_id, task, llm_config_id) "
            "VALUES (:user, :task, :config)"
        ),
        {"user": user, "task": task, "config": config},
    )


def test_the_check_the_unique_key_the_cascades_and_the_repeatable_downgrade():
    module = load_revision_module(REVISION)
    with shared_engine.connect() as lock_conn, lock_conn.begin():
        acquire_ddl_lock_exclusive(lock_conn)
        with scratch_connection("ot_v490") as conn:
            conn.execute(text(_PREREQUISITES))
            _apply(conn, module.upgrade)
            _apply(conn, module.upgrade)  # idempotent

            for task in LLMTask:
                conn.execute(text("DELETE FROM llm_task_assignment"))
                _assign(conn, task=task.value)
            conn.execute(text("DELETE FROM llm_task_assignment"))

            _assign(conn)
            _rejects(conn, _assign)  # one connection per (user, task)
            _rejects(conn, _assign, task="made_up", user=2)
            _rejects(conn, _assign, user=99)  # no such user
            _rejects(conn, _assign, user=2, config=99)  # no such connection
            _assign(conn, task="chat")  # another task of the same user
            _assign(conn, user=2)  # the same task for another user

            count = "SELECT count(*) FROM llm_task_assignment"
            conn.execute(text("DELETE FROM user_llm_settings WHERE id = 1"))
            assert conn.execute(text(count)).scalar() == 0  # the task falls back to the default

            _assign(conn, config=2)
            conn.execute(text('DELETE FROM "user" WHERE id = 1'))
            assert conn.execute(text(count)).scalar() == 0

            _apply(conn, module.downgrade)
            _apply(conn, module.downgrade)
            assert "llm_task_assignment" not in set(inspect(conn).get_table_names())
