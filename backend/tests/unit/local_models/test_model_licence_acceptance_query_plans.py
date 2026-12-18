"""The licence acceptance queries use their indexes at 20,000 rows. Needs Postgres.

Each repository call is captured with its parameters, then EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads the table
sequentially has no usable index for that query. The rows are written once into a cached template
(``PLAN_SEED``, ``fixtures/seed_cache.py``); each module runs on its own copy and every test is
rolled back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from app_plan import app_explain
from app_plan import assert_no_seq_scan
from app_plan import capture
from app_plan import index_scans
from app_plan import render
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.services.local_models import licence_acceptance_queries as q
from tests.fixtures.seed_cache import Seed

pytestmark = pytest.mark.unit


def _plans(db, call: Callable[[], Any]) -> list[dict[str, Any]]:
    """The plan of every statement ``call`` issues, under ``enable_seqscan = off``."""
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=True) for c in captured]


def _seed(conn: Connection) -> dict[str, Any]:
    conn.execute(
        text(
            "INSERT INTO model_licence_acceptance (uuid, model_id, licence_id, licence_sha256, "
            "accepted_at, accepted_by_kind, method, tool_version, line_sha256) "
            "SELECT gen_random_uuid(), 'plan-m' || (n % 50), 'lic', md5(n::text) || md5(n::text), "
            "now() - n * interval '1 second', 'os_user', 'flag', '0.8.0', "
            "md5('l' || n) || md5('m' || n) FROM generate_series(1, 20000) n"
        )
    )
    return {"rows": 20000}


#: Built once per schema and recipe, copied per module (``fixtures/seed_cache.py``).
PLAN_SEED = Seed(_seed)


def test_the_acceptance_lookup_uses_the_model_version_index(seed_session):
    plans = _plans(seed_session, lambda: q.is_accepted(seed_session, "plan-m7", "a" * 64))
    for plan in plans:
        assert_no_seq_scan(plan)
    assert any(
        name == "ix_model_licence_acceptance_model_version"
        for plan in plans
        for name, _ in index_scans(plan)
    ), [render(p) for p in plans]


def test_the_catalog_page_lookup_is_one_statement_over_the_index(seed_session):
    plans = _plans(seed_session, lambda: q.accepted_versions(seed_session, ["plan-m1", "plan-m2"]))
    assert len(plans) == 1
    assert_no_seq_scan(plans[0])


def _rows(n: int, tag: str) -> list[dict[str, object]]:
    from datetime import UTC
    from datetime import datetime
    from uuid import uuid4

    return [
        {
            "uuid": uuid4(),
            "model_id": f"{tag}-{i}",
            "licence_id": "lic",
            "licence_sha256": "a" * 64,
            "accepted_at": datetime(2026, 12, 5, tzinfo=UTC),
            "accepted_by_kind": "os_user",
            "accepted_by_user_uuid": None,
            "accepted_by_os_user": "ops",
            "accepted_by_host": "box",
            "method": "flag",
            "tool_version": "0.8.0",
            "line_sha256": f"{i:02x}".ljust(64, "b"),
        }
        for i in range(n)
    ]


def test_an_import_of_many_lines_is_one_statement_and_skips_known_ones(seed_session):
    """Red against the per-line INSERT: one statement per line."""
    rows = _rows(25, "bulk")
    captured = capture(seed_session, lambda: q.insert_new(seed_session, rows))
    assert len(captured) == 1, [c.statement[:60] for c in captured]
    assert_no_seq_scan(app_explain(seed_session, captured[0], forced=True))
    assert q.insert_new(seed_session, rows) == set(), "a repeat inserts nothing"
    assert q.insert_new(seed_session, []) == set()
