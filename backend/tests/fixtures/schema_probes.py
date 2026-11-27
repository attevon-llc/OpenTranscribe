"""Questions the migration-consistency suites ask the live schema."""

from __future__ import annotations

from sqlalchemy import inspect


def column_exists(conn, table: str, column: str) -> bool:
    """Whether ``table`` is present in the connection's default schema and has ``column``."""
    inspector = inspect(conn)
    return inspector.has_table(table) and any(
        found["name"] == column for found in inspector.get_columns(table)
    )
