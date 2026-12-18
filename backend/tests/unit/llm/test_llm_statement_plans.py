"""The statements of the LLM repository modules read an index, never a whole table (BE-9b.4).

Every public function of ``llm_config_queries``, ``llm_task_queries``, ``llm_budget_queries``,
``llm_spend_queries`` and ``usage_event_queries`` is captured as it runs and EXPLAINed with
``enable_seqscan = off`` as the request role (``tests/app_plan.py``): a plan that still scans a
table sequentially has no usable index for that statement. The tables are empty, so this proves
an index CAN serve each statement, which is what an added index would be needed for. The
functions that already have a plan test of their own (``test_llm_connection_query_plans.py``)
are not repeated. Needs the migrated Postgres.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from app.core.enums import LLMTask
from app.services.llm import auto_llm_settings_queries as aq
from app.services.llm import llm_budget_queries as bq
from app.services.llm import llm_config_queries as cq
from app.services.llm import llm_spend_queries as sq
from app.services.llm import llm_task_queries as tq
from app.services.llm import usage_event_queries as uq
from tests.fixtures.db_session_support import add_user

pytestmark = pytest.mark.unit

#: Name -> why a sequential scan is accepted for it. Empty: every statement has an index.
SEQ_SCAN_ALLOWED: dict[str, str] = {}

NOW = datetime(2026, 12, 18, tzinfo=UTC)
TOKEN_TYPES = ["chat.tokens", "summary.tokens"]


def _calls(db: Session, uid: int) -> dict[str, Callable[[], object]]:
    some = uuid.uuid4()
    task = next(iter(LLMTask))
    return {
        "list_own_llm_configs": lambda: cq.list_own_llm_configs(db, uid),
        "count_own_llm_configs": lambda: cq.count_own_llm_configs(db, uid),
        "list_shared_llm_configs": lambda: cq.list_shared_llm_configs(db, uid, None),
        "find_visible_llm_config": lambda: cq.find_visible_llm_config(db, 1, uid, None),
        "find_visible_llm_config_by_uuid": lambda: cq.find_visible_llm_config_by_uuid(
            db, some, uid, None
        ),
        "find_usable_llm_config": lambda: cq.find_usable_llm_config(db, 1, uid),
        "llm_config_is_visible": lambda: cq.llm_config_is_visible(db, 1, uid, None),
        "find_own_llm_config_by_uuid": lambda: cq.find_own_llm_config_by_uuid(db, some, uid),
        "find_own_llm_config_by_name": lambda: cq.find_own_llm_config_by_name(db, uid, "n"),
        "find_other_own_llm_config": lambda: cq.find_other_own_llm_config(db, uid, 1),
        "find_own_llm_config": lambda: cq.find_own_llm_config(db, uid, 1),
        "deactivate_other_llm_configs": lambda: cq.deactivate_other_llm_configs(db, uid, 1),
        "delete_all_own_llm_configs": lambda: cq.delete_all_own_llm_configs(db, uid),
        "clear_assignment": lambda: tq.clear_assignment(db, uid, task),
        "ensure_counter": lambda: bq.ensure_counter(
            db, "user_day", uid, "2026-12-18", TOKEN_TYPES, NOW, NOW + timedelta(days=1)
        ),
        "take": lambda: bq.take(db, "user_day", uid, "2026-12-18", 10, 100),
        "counter_used": lambda: bq.counter_used(db, "user_day", uid, "2026-12-18"),
        "adjust": lambda: bq.adjust(db, "user_day", uid, "2026-12-18", 5),
        "events_sum": lambda: bq.events_sum(db, TOKEN_TYPES, NOW, NOW + timedelta(days=1), uid),
        "user_day_counters": lambda: sq.user_day_counters(db, "2026-12"),
        "event_day_totals": lambda: sq.event_day_totals(
            db, TOKEN_TYPES, NOW, NOW + timedelta(days=31)
        ),
        "usage_groups": lambda: sq.usage_groups(db, TOKEN_TYPES, NOW, NOW + timedelta(days=31)),
        "users_by_ids": lambda: sq.users_by_ids(db, [uid, 2]),
        "list_user_values": lambda: aq.list_user_values(db, [uid], ["auto_topic_extraction"]),
        "file_owner": lambda: uq.file_owner(db, 1),
        "user_events_since": lambda: uq.user_events_since(db, uid, None, NOW),
        "daily_token_totals": lambda: uq.daily_token_totals(db, uid, None, NOW, TOKEN_TYPES),
    }


_CASES = [
    "list_own_llm_configs",
    "count_own_llm_configs",
    "list_shared_llm_configs",
    "find_visible_llm_config",
    "find_visible_llm_config_by_uuid",
    "find_usable_llm_config",
    "llm_config_is_visible",
    "find_own_llm_config_by_uuid",
    "find_own_llm_config_by_name",
    "find_other_own_llm_config",
    "find_own_llm_config",
    "deactivate_other_llm_configs",
    "delete_all_own_llm_configs",
    "clear_assignment",
    "ensure_counter",
    "take",
    "counter_used",
    "adjust",
    "events_sum",
    "user_day_counters",
    "event_day_totals",
    "usage_groups",
    "users_by_ids",
    "list_user_values",
    "file_owner",
    "user_events_since",
    "daily_token_totals",
]


@pytest.mark.parametrize("name", _CASES)
def test_each_llm_statement_reads_an_index_never_a_table_scan(db_session, name):
    calls = _calls(db_session, add_user(db_session, kind="user").id)
    assert set(calls) == set(_CASES)

    def run() -> None:
        with contextlib.suppress(NoResultFound):
            calls[name]()

    statements = capture(db_session, run)
    assert statements, f"{name} issued no statement"
    if name in SEQ_SCAN_ALLOWED:
        return
    for statement in statements:
        assert_no_seq_scan(app_explain(db_session, statement, forced=True))
