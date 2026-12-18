"""The grouped read behind the concurrent-session sweep. Does not commit."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session


def users_over_session_limit(db: Session, limit: int) -> list[Any]:
    """``(user_id, active_count)`` of every user with more than ``limit`` live sessions."""
    rows = db.execute(
        text(
            """
            SELECT user_id, count(*) AS active_count
              FROM refresh_token
             WHERE revoked_at IS NULL
               AND expires_at > now()
             GROUP BY user_id
            HAVING count(*) > :limit
            """
        ),
        {"limit": limit},
    ).fetchall()
    return list(rows)
