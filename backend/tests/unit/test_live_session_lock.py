"""The per-user session lock (issue #69): it serialises two session requests of one user and
nothing else."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from app.services.live import session_queries

pytestmark = pytest.mark.unit


def test_the_per_user_lock_does_not_block_foreign_key_inserts() -> None:
    """``FOR UPDATE`` on the user row would make every insert that references the user (an
    upload by the same user) wait for the session request; ``FOR NO KEY UPDATE`` still serialises
    two session requests and blocks neither (PostgreSQL, explicit locking: row-level lock modes)."""
    db = MagicMock()

    session_queries.lock_user_for_session_creation(db, 7)

    statement = db.execute.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert sql.rstrip().endswith("FOR NO KEY UPDATE")
