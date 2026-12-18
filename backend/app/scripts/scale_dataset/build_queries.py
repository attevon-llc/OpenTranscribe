"""The two reads ``build`` makes on the target database before and after a build."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection


def count_users_with_email(conn: Connection, email: str) -> int:
    """How many accounts have exactly this email (the dataset's first bot marks a built dataset)."""
    return int(
        conn.execute(
            text('SELECT count(*) FROM "user" WHERE email = :e'), {"e": email}
        ).scalar_one()
    )


def alembic_head(conn: Connection) -> str:
    """The alembic revision the database is at."""
    return str(conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one())
