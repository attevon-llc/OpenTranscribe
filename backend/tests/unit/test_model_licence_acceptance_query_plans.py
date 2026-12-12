"""The licence acceptance queries use their indexes at 20,000 rows. Needs Postgres.

Each repository call is captured with its parameters, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads the table
sequentially has no usable index for that query.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_index_used
from app_plan import assert_no_seq_scan
from app_plan import assert_no_sort
from app_plan import capture
from app_plan import index_scans
from app_plan import render
from sqlalchemy import text

from app.services.local_models import licence_acceptance_queries as q

pytestmark = pytest.mark.unit


def _plans(db, call: Callable[[], Any]) -> list[dict[str, Any]]:
    """The plan of every statement ``call`` issues, under ``enable_seqscan = off``."""
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=True) for c in captured]


@pytest.fixture
def seeded(db_session):
    db_session.execute(
        text(
            "INSERT INTO model_licence_acceptance (uuid, model_id, licence_id, licence_sha256, "
            "accepted_at, accepted_by_kind, method, tool_version, line_sha256) "
            "SELECT gen_random_uuid(), 'plan-m' || (n % 50), 'lic', md5(n::text) || md5(n::text), "
            "now() - n * interval '1 second', 'os_user', 'flag', '0.8.0', "
            "md5('l' || n) || md5('m' || n) FROM generate_series(1, 20000) n"
        )
    )
    db_session.execute(text("ANALYZE model_licence_acceptance"))
    return db_session


def test_the_acceptance_lookup_uses_the_model_version_index(seeded):
    plans = _plans(seeded, lambda: q.is_accepted(seeded, "plan-m7", "a" * 64))
    for plan in plans:
        assert_no_seq_scan(plan)
    assert any(
        name == "ix_model_licence_acceptance_model_version"
        for plan in plans
        for name, _ in index_scans(plan)
    ), [render(p) for p in plans]


def test_the_catalog_page_lookup_is_one_statement_over_the_index(seeded):
    plans = _plans(seeded, lambda: q.accepted_versions(seeded, ["plan-m1", "plan-m2"]))
    assert len(plans) == 1
    assert_no_seq_scan(plans[0])


@pytest.mark.parametrize("after", [None, (datetime(2026, 1, 1, tzinfo=UTC), 10_000)])
def test_the_admin_list_pages_on_the_recent_index_with_no_sort(seeded, after):
    plans = _plans(seeded, lambda: q.page(seeded, after=after, limit=50))
    assert_index_used(plans[0], "ix_model_licence_acceptance_recent")
    assert_no_sort(plans[0])
