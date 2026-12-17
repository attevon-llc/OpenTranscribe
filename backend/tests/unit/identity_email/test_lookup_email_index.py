"""Which ``lower(email)`` index the runner builds (audit D9), with the database calls replaced.

Unique when no two accounts differ only in case, then the plain one is dropped; plain while
such a pair exists, so lookups stay indexed and startup never fails on legacy data. The real
build against Postgres is ``tests/unit/identity_email/test_v502_migration_consistency.py``.
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy.engine import Connection

from app.db import lookup_indexes as li


class Conn:
    def __init__(self):
        self.sql: list[str] = []

    def execute(self, statement, params=None):
        self.sql.append(str(statement))


@pytest.fixture
def built(monkeypatch):
    calls: list[list[str]] = []

    def fake_ensure(conn, specs, **_):
        calls.append([s.name for s in specs])
        return {s.name: "built" for s in specs}

    monkeypatch.setattr(li.concurrent_indexes, "ensure_concurrently", fake_ensure)
    monkeypatch.setattr(
        li.concurrent_indexes,
        "index_names",
        lambda conn, table, names, *, valid: {li.USER_LOWER_EMAIL.name} if valid else set(),
    )
    return calls


def test_no_collision_builds_the_unique_index_and_drops_the_plain_one(monkeypatch, built):
    monkeypatch.setattr(li, "email_case_collisions", lambda conn: (0, 0))
    conn = Conn()

    outcome = li.ensure_email_index(cast(Connection, conn))

    assert built == [["uq_user_lower_email"]]
    assert outcome == {"uq_user_lower_email": "built", "ix_user_lower_email": "dropped"}
    assert any("DROP INDEX CONCURRENTLY IF EXISTS ix_user_lower_email" in s for s in conn.sql)


def test_a_collision_keeps_the_plain_index_and_skips_the_unique_one(monkeypatch, built, caplog):
    monkeypatch.setattr(li, "email_case_collisions", lambda conn: (1, 2))
    conn = Conn()

    outcome = li.ensure_email_index(cast(Connection, conn))

    assert built == [["ix_user_lower_email"]]
    assert outcome == {"uq_user_lower_email": "skipped", "ix_user_lower_email": "built"}
    assert conn.sql == [], "nothing is dropped while a pair differs only in case"
    assert "1 email address(es) are held by 2 accounts" in caplog.text
