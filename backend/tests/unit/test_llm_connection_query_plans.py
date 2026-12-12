"""Every per-task, health and per-connection usage query uses its named index (plan 14, 16.5).

Each repository call is captured as it runs, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads the table sequentially has no usable index for
that query. Rows are seeded in bulk first so the statistics describe a populated table. Needs the
migrated Postgres: wave suite.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text

from app.core.enums import LLMTask
from app.db.llm_usage_indexes import LLM_CONFIG_TIME
from app.models.user_llm_settings import UserLLMSettings
from app.services import llm_config_queries as config_queries
from app.services import llm_connection_usage_queries as usage_queries
from app.services import llm_task_queries as task_queries
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_TASKS = [t.value for t in LLMTask]


def _seed_world(db_session):
    """One user with five connections, an assignment per task, and a populated ``usage_event``."""
    user = make_user(db_session, "plans")
    configs = []
    for n in range(5):
        row = UserLLMSettings(
            user_id=user.id,
            name=f"plan-{n}-{uuid.uuid4().hex[:6]}",
            provider="ollama",
            model_name="m",
            base_url="http://ollama:11434/v1",
            max_tokens=8192,
            temperature="0.3",
        )
        db_session.add(row)
        configs.append(row)
    db_session.commit()
    for task, config in zip(LLMTask, configs, strict=True):
        task_queries.set_assignment(db_session, user.id, task, config.id)
    db_session.commit()
    db_session.execute(
        text(
            "INSERT INTO usage_event (id, user_id, llm_config_id, event_type, quantity, unit, "
            "event_metadata, created_at) "
            "SELECT gen_random_uuid(), :user, :config, 'summary.tokens', 100, 'tokens', "
            '\'{"provider": "ollama", "model": "m"}\'::jsonb, now() - (g || \' minutes\')::interval '
            "FROM generate_series(1, 5000) g"
        ),
        {"user": user.id, "config": configs[0].id},
    )
    db_session.execute(text("ANALYZE usage_event"))
    return user, configs


@pytest.fixture
def world(db_session):
    return _seed_world(db_session)


@pytest.fixture
def ddl_world(ddl_session):
    """``world`` in the module's clone, for the test that creates an index."""
    return _seed_world(ddl_session)


def test_resolving_a_task_uses_the_unique_user_task_index(db_session, world):
    user, _ = world
    plan = explain_last(
        db_session,
        lambda: task_queries.find_assigned_config_id(db_session, user.id, LLMTask.CHAT),
        forced=True,
    )
    assert_index_used(plan, "uq_llm_task_assignment_user_task")


def test_listing_a_users_assignments_uses_the_unique_index_prefix(db_session, world):
    user, _ = world
    plan = explain_last(
        db_session, lambda: task_queries.list_assignments(db_session, user.id), forced=True
    )
    assert_no_seq_scan(plan, "llm_task_assignment")
    assert_index_used(plan, "uq_llm_task_assignment_user_task")


def test_the_tasks_using_a_page_of_connections_is_one_indexed_query(db_session, world):
    user, configs = world
    plan = explain_last(
        db_session,
        lambda: task_queries.tasks_using_configs(db_session, user.id, [c.id for c in configs]),
        forced=True,
    )
    assert_no_seq_scan(plan, "llm_task_assignment")
    assert_index_used(plan, "uq_llm_task_assignment_user_task")


def test_the_reverse_lookup_by_connection_uses_the_connection_index(db_session, world):
    user, configs = world
    plan = explain_last(
        db_session,
        lambda: task_queries.clear_assignments_of_others(
            db_session, configs[0].id, owner_id=user.id + 1
        ),
        forced=True,
    )
    assert_index_used(plan, "ix_llm_task_assignment_config")


@pytest.mark.parametrize("stamp", ["used", "error"])
def test_a_health_stamp_is_a_primary_key_update(db_session, world, stamp):
    _, configs = world
    call = (
        (lambda: config_queries.mark_config_used(db_session, configs[0].id, min_interval_s=60))
        if stamp == "used"
        else (
            lambda: config_queries.mark_config_error(
                db_session, configs[0].id, "timeout", min_interval_s=60
            )
        )
    )
    plan = explain_last(db_session, call, forced=True)
    assert_index_used(plan, "user_llm_settings_pkey")
    assert_no_seq_scan(plan, "user_llm_settings")


def test_the_thirty_day_usage_sum_uses_the_partial_connection_time_index(ddl_session, ddl_world):
    """The runner builds the index CONCURRENTLY after the upgrade; here the same definition is
    created inside the test's transaction (rolled back) so the plan is the one it would give."""
    user, configs = ddl_world
    ddl_session.execute(
        text(LLM_CONFIG_TIME.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
    )
    ddl_session.execute(text("ANALYZE usage_event"))
    since = datetime.now(UTC) - timedelta(days=30)
    plan = explain_last(
        ddl_session,
        lambda: usage_queries.usage_groups_by_config(
            ddl_session, [c.id for c in configs], user.id, since
        ),
        forced=True,
    )
    assert_index_used(plan, LLM_CONFIG_TIME.name)
    assert_no_seq_scan(plan, "usage_event")
