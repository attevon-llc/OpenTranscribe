"""EXPLAIN the last statement a repository call issues, with sequential scans disabled.

A plan that still reads a table sequentially under ``enable_seqscan = off`` has no usable index
for that query. Needs a real Postgres session (``db_session``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import text


def plan_of(db: Any, call: Callable[[], Any]) -> str:
    """Run ``call`` on ``db``, then return the EXPLAIN plan of the last statement it executed."""
    captured: list[Any] = []
    real_execute = db.execute

    def spy(stmt, *a, **k):
        captured.append(stmt)
        return real_execute(stmt, *a, **k)

    db.execute = spy
    try:
        call()
    finally:
        del db.execute
    assert captured, "the repository function issued no statement"
    db.execute(text("SET LOCAL enable_seqscan = off"))
    sql = str(captured[-1].compile(db.get_bind(), compile_kwargs={"literal_binds": True}))
    return "\n".join(r[0] for r in db.execute(text("EXPLAIN " + sql)))
