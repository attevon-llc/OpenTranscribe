"""Every ``system_setting_queries`` statement is served by an index. Needs Postgres.

Each call is captured with its parameters and EXPLAINed with ``enable_seqscan = off``
(``tests/app_plan.py``): a plan that still reads a table sequentially has no usable index. The
``system_settings`` lookups use the unique index on ``key``; the per-user read uses
``user_setting``'s ``user_id``/``setting_key`` indexes. Every test is rolled back.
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

from app.services.system import system_setting_queries as q

pytestmark = pytest.mark.unit


def _plans(db, call: Callable[[], Any]) -> list[dict[str, Any]]:
    captured = capture(db, call)
    assert captured, "the query function issued no statement"
    return [app_explain(db, c, forced=True) for c in captured]


def _assert_indexed(plans: list[dict[str, Any]]) -> None:
    for plan in plans:
        assert_no_seq_scan(plan)


def test_reads_by_key_use_the_key_index(db_session):
    q.upsert_setting(db_session, "plan.test_key", "1", None)
    plans = _plans(db_session, lambda: q.find_system_setting(db_session, "plan.test_key"))
    plans += _plans(db_session, lambda: q.setting_values(db_session, ["plan.test_key", "x.y"]))
    _assert_indexed(plans)
    assert all(index_scans(p) for p in plans), [render(p) for p in plans]


def test_writes_by_key_use_the_key_index(db_session):
    plans = _plans(db_session, lambda: q.upsert_setting(db_session, "plan.a", "1", "d"))
    plans += _plans(db_session, lambda: q.insert_setting_if_absent(db_session, "plan.b", "2", None))
    plans += _plans(
        db_session,
        lambda: q.upsert_settings(db_session, {"plan.c": ("3", None), "plan.d": ("4", "")}),
    )
    plans += _plans(db_session, lambda: q.delete_setting(db_session, "plan.a"))
    assert len(plans) == 6, "two writes read their row back; the batch and the delete do not"
    _assert_indexed(plans)


def test_a_users_settings_read_uses_an_index(db_session, normal_user):
    plans = _plans(
        db_session,
        lambda: q.user_setting_values(db_session, normal_user.id, ["a", "b"]),
    )
    assert len(plans) == 1
    _assert_indexed(plans)
