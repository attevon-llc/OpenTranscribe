"""The statements ``snapshot`` and ``restore`` run on the maintenance database.

``CREATE DATABASE ... TEMPLATE`` and ``DROP DATABASE`` cannot run in a transaction block, so the
caller passes a connection of an AUTOCOMMIT engine on the ``postgres`` database. Identifiers are
quoted by the PostgreSQL dialect, never interpolated raw.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

_PREPARER = postgresql.dialect().identifier_preparer


def _quote(name: str) -> str:
    """The name as an always-quoted identifier (a database name may carry upper case)."""
    return _PREPARER.quote_identifier(name)


def count_sessions(conn: Connection, database: str) -> int:
    """How many sessions are connected to ``database`` (``pg_stat_activity``)."""
    return int(
        conn.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE datname = :d"), {"d": database}
        ).scalar_one()
    )


def database_exists(conn: Connection, name: str) -> bool:
    """Whether a database called ``name`` exists."""
    found = conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": name})
    return found.first() is not None


def create_database_from_template(conn: Connection, target: str, template: str) -> None:
    """``CREATE DATABASE target TEMPLATE template`` (a file-level copy)."""
    conn.execute(text(f"CREATE DATABASE {_quote(target)} TEMPLATE {_quote(template)}"))


def drop_database(conn: Connection, name: str) -> None:
    """``DROP DATABASE name``."""
    conn.execute(text(f"DROP DATABASE {_quote(name)}"))
