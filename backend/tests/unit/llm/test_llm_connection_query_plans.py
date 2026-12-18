"""Every per-task, health and per-connection usage query uses its named index (plan 14, 16.5).

Each repository call is captured as it runs, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads the table sequentially has no usable index for
that query. Rows are seeded in bulk first so the statistics describe a populated table: once, into
a cached template (``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on its own copy
and every test is rolled back. Needs the migrated Postgres: wave suite.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import explain_last
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from app.core.enums import LLMTask
from app.db.llm_usage_indexes import LLM_CONFIG_TIME
from app.models.user_llm_settings import UserLLMSettings
from app.services.llm import llm_config_queries as config_queries
from app.services.llm import llm_connection_usage_queries as usage_queries
from app.services.llm import llm_task_queries as task_queries
from tests.fixtures.seed_cache import Seed
from tests.fixtures.tag_world import make_user

pytestmark = pytest.mark.unit

_TASKS = [t.value for t in LLMTask]
#: Owners whose assignments sit beside the seeded user's, so ``user_id`` is selective.
OTHER_OWNERS = 400


def _seed(conn: Connection) -> dict[str, Any]:
    """One user with five connections, an assignment per task, and a populated ``usage_event``.

    The partial connection-time index is built CONCURRENTLY by the runner after the upgrade (the
    migrated template already has it); the same definition is created here if it is missing, so
    the plan is the one it would give.
    """
    with Session(bind=conn) as session:
        user = make_user(session, "plans")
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
            session.add(row)
            configs.append(row)
        session.commit()
        for task, config in zip(LLMTask, configs, strict=True):
            task_queries.set_assignment(session, user.id, task, config.id)
        session.commit()
        # Other owners' assignments: with one user's five rows, ``user_id`` filters nothing and
        # every index of the table costs the same, so the plan named whichever the planner
        # happened to price lowest (a full scan of the connection index, filtered).
        session.execute(
            text(
                'WITH u AS (INSERT INTO "user" (email, hashed_password, full_name) '
                "SELECT 'plan-llm-' || n || '-' || :tag || '@example.com', 'x', 'plan llm' "
                "FROM generate_series(1, :owners) n RETURNING id), "
                "c AS (INSERT INTO user_llm_settings (user_id, name, provider, model_name) "
                "SELECT id, 'plan-other', 'ollama', 'm' FROM u RETURNING id, user_id) "
                "INSERT INTO llm_task_assignment (user_id, task, llm_config_id) "
                "SELECT c.user_id, t.task, c.id FROM c CROSS JOIN unnest(CAST(:tasks AS text[])) "
                "AS t(task)"
            ),
            {"owners": OTHER_OWNERS, "tag": uuid.uuid4().hex[:8], "tasks": _TASKS},
        )
        session.commit()
        session.execute(
            text(
                "INSERT INTO usage_event (id, user_id, llm_config_id, event_type, quantity, unit, "
                "event_metadata, created_at) "
                "SELECT gen_random_uuid(), :user, :config, 'summary.tokens', 100, 'tokens', "
                '\'{"provider": "ollama", "model": "m"}\'::jsonb, '
                "now() - (g || ' minutes')::interval "
                "FROM generate_series(1, 5000) g"
            ),
            {"user": user.id, "config": configs[0].id},
        )
        session.execute(
            text(LLM_CONFIG_TIME.create_sql().replace("INDEX CONCURRENTLY", "INDEX IF NOT EXISTS"))
        )
        session.commit()
        return {"user": int(user.id), "configs": [int(c.id) for c in configs]}


#: The usage rows are ``now()``-relative and the sum reads the last thirty days, so the cached
#: template is rebuilt daily (``time_relative``).
PLAN_SEED = Seed(_seed, time_relative=True, sources=(make_user, task_queries.set_assignment))


def test_resolving_a_task_uses_the_unique_user_task_index(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: task_queries.find_assigned_config_id(
            seed_session, seed_handle["user"], LLMTask.CHAT
        ),
        forced=True,
    )
    assert_index_used(plan, "uq_llm_task_assignment_user_task")


def test_listing_a_users_assignments_uses_the_unique_index_prefix(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: task_queries.list_assignments(seed_session, seed_handle["user"]),
        forced=True,
    )
    assert_no_seq_scan(plan, "llm_task_assignment")
    assert_index_used(plan, "uq_llm_task_assignment_user_task")


def test_the_tasks_using_a_page_of_connections_is_one_indexed_query(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: task_queries.tasks_using_configs(
            seed_session, seed_handle["user"], list(seed_handle["configs"])
        ),
        forced=True,
    )
    assert_no_seq_scan(plan, "llm_task_assignment")
    assert_index_used(plan, "uq_llm_task_assignment_user_task")


def test_the_reverse_lookup_by_connection_uses_the_connection_index(seed_session, seed_handle):
    plan = explain_last(
        seed_session,
        lambda: task_queries.clear_assignments_of_others(
            seed_session, seed_handle["configs"][0], owner_id=seed_handle["user"] + 1
        ),
        forced=True,
    )
    assert_index_used(plan, "ix_llm_task_assignment_config")


@pytest.mark.parametrize("stamp", ["used", "error"])
def test_a_health_stamp_is_a_primary_key_update(seed_session, seed_handle, stamp):
    call = (
        (
            lambda: config_queries.mark_config_used(
                seed_session, seed_handle["configs"][0], min_interval_s=60
            )
        )
        if stamp == "used"
        else (
            lambda: config_queries.mark_config_error(
                seed_session, seed_handle["configs"][0], "timeout", min_interval_s=60
            )
        )
    )
    plan = explain_last(seed_session, call, forced=True)
    assert_index_used(plan, "user_llm_settings_pkey")
    assert_no_seq_scan(plan, "user_llm_settings")


def test_the_thirty_day_usage_sum_uses_the_partial_connection_time_index(seed_session, seed_handle):
    """The index is in the copy (the recipe made sure), with the table analysed."""
    since = datetime.now(UTC) - timedelta(days=30)
    plan = explain_last(
        seed_session,
        lambda: usage_queries.usage_groups_by_config(
            seed_session, list(seed_handle["configs"]), seed_handle["user"], since
        ),
        forced=True,
    )
    assert_index_used(plan, LLM_CONFIG_TIME.name)
    assert_no_seq_scan(plan, "usage_event")
