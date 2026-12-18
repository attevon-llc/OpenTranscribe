"""``upsert_user_settings`` is one ``INSERT ... ON CONFLICT`` arbitrated by the unique constraint.

The conflict target must be the index that already enforces one row per ``(user_id,
setting_key)``: a plan whose arbiter is another index (or none) would let two concurrent saves of
one key insert two rows or fail. Explained as the request role (``app_plan``) from the statement
the call really issued. Needs Postgres.
"""

from __future__ import annotations

import pytest
from app_plan import app_explain
from app_plan import capture

from app.services.accounts import user_setting_queries as q

pytestmark = pytest.mark.unit

ARBITER = "user_setting_user_id_setting_key_key"


def test_the_upsert_is_a_single_insert_that_updates_on_the_unique_constraint(
    db_session, normal_user
):
    captured = capture(
        db_session,
        lambda: q.upsert_user_settings(db_session, normal_user.id, {"plan_a": 1, "plan_b": True}),
    )
    assert len(captured) == 1, "one statement for any number of keys"

    plan = app_explain(db_session, captured[0], analyze=True)

    assert plan["Node Type"] == "ModifyTable" and plan["Operation"] == "Insert"
    assert plan["Conflict Resolution"] == "UPDATE"
    assert plan["Conflict Arbiter Indexes"] == [ARBITER]


def test_the_arbiter_is_a_unique_index_over_exactly_the_conflict_columns(db_session):
    from sqlalchemy import text

    columns = db_session.execute(
        text(
            "SELECT array_agg(a.attname ORDER BY k.ord) FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) "
            "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum "
            "WHERE c.relname = :name AND i.indisunique GROUP BY c.relname"
        ),
        {"name": ARBITER},
    ).scalar_one()

    assert columns == ["user_id", "setting_key"]
