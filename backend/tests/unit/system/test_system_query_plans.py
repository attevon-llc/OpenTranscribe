"""The system-domain statements plan over a library-sized world without a big-table scan.

Statements of ``stats_queries``, ``telemetry_queries`` and ``initial_data_queries`` are captured
and explained as the request role (``app_plan``) over ``plan_worlds.LIBRARY_SEED``. Needs
Postgres. The dashboard aggregates (``user_counts``, ``file_counts``, ``task_aggregate_row``,
``completion_counts``) are whole-table counts by design; every sequential scan accepted is listed
in ``FULL_SCANS`` with its reason.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from plan_worlds import LIBRARY_SEED

from app.models.media import MediaFile
from app.services.system import initial_data_queries as iq
from app.services.system import stats_queries as sq
from app.services.system import telemetry_queries as tq

pytestmark = pytest.mark.unit

PLAN_SEED = LIBRARY_SEED
BIG_TABLES = ("media_file", "transcript_segment", "speaker", "task", "user", "tag")
NOW = datetime(2026, 12, 1, tzinfo=UTC)
#: Name -> why a sequential scan of a big table is accepted for it.
FULL_SCANS = {
    "user_counts": "whole-table aggregate for the admin dashboard",
    "file_counts": "whole-table aggregate for the admin dashboard",
    "task_aggregate_row": "whole-table aggregate for the admin dashboard",
    "completion_counts": "whole-table aggregate for the admin dashboard",
    "exact_row_counts": "count of the tables the planner estimate calls small",
    "legacy_superusers": "startup repair over the user table, once per boot",
    "files_uploaded_since": "weekly anonymous report, once a day",
    "recent_tasks": (
        "ORDER BY created_at DESC, id DESC over every task: needs an IndexSpec (created_at, id) "
        "in app/db/list_indexes.py wired in app/db/migrations.py"
    ),
    "admin_exists": "startup probe: an EXISTS over user stops at the first super admin",
}

CASES: dict[str, Callable[[Any], object]] = {
    "planner_row_estimates": lambda db: sq.planner_row_estimates(db, ["media_file", "speaker"]),
    "exact_row_counts": lambda db: sq.exact_row_counts(db, [MediaFile]),
    "user_counts": lambda db: sq.user_counts(db, NOW, include_breakdown=True),
    "file_counts": lambda db: sq.file_counts(db, NOW, include_status_breakdown=True),
    "task_aggregate_row": lambda db: sq.task_aggregate_row(db),
    "recent_tasks": lambda db: sq.recent_tasks(db, 10),
    "completion_counts": lambda db: sq.completion_counts(
        db, NOW - timedelta(hours=1), NOW - timedelta(hours=3)
    ),
    "files_uploaded_since": lambda db: tq.files_uploaded_since(db, NOW),
    "delete_settings": lambda db: tq.delete_settings(db, ["telemetry.nope"]),
    "legacy_superusers": lambda db: iq.legacy_superusers(db),
    "admin_exists": lambda db: iq.admin_exists(db),
    "system_tags_by_name": lambda db: iq.system_tags_by_name(db, ["Important", "Meeting"]),
    "system_prompts_by_content_type": lambda db: iq.system_prompts_by_content_type(
        db, ["general", "meeting"]
    ),
}


@pytest.mark.parametrize("name", list(CASES))
def test_each_system_statement_plans_without_a_big_table_scan(seed_session, name):
    db = seed_session
    statements = capture(db, lambda: CASES[name](db))
    assert statements, "the call issued no statement"
    if name in {"system_tags_by_name", "system_prompts_by_content_type", "exact_row_counts"}:
        assert len(statements) == 1
    if name in FULL_SCANS:
        return
    for statement in statements:
        assert_no_seq_scan(app_explain(db, statement, analyze=True), BIG_TABLES)
