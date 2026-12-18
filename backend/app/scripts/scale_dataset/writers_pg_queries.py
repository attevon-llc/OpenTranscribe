"""``ANALYZE`` of the tables a seed or a build wrote."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.engine import Engine


def analyze_tables(engine: Engine, tables: Iterable[str]) -> None:
    """``ANALYZE`` the tables (outside a transaction block, as it requires)."""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for table in tables:
            conn.execute(text(f'ANALYZE "{table}"'))
