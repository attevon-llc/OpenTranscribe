"""The reads the ``scale_dataset`` commands make about their owner account and its files."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection


def user_id_by_email(conn: Connection, email: str) -> int:
    """The id of the account with this email; raises ``NoResultFound`` when there is none."""
    return int(
        conn.execute(text('SELECT id FROM "user" WHERE email = :e'), {"e": email}).scalar_one()
    )


def first_completed_file_uuid(conn: Connection, owner_email: str) -> Any:
    """The uuid of the owner's oldest completed file; raises ``NoResultFound`` when there is none."""
    return conn.execute(
        text(
            'SELECT mf.uuid FROM media_file mf JOIN "user" u ON u.id = mf.user_id '
            "WHERE u.email = :e AND mf.status = 'completed' ORDER BY mf.id LIMIT 1"
        ),
        {"e": owner_email},
    ).scalar_one()
