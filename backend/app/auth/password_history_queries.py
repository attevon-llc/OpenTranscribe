"""Every statement over ``password_history`` (the reuse check and its pruning).

A user's rows are found through ``idx_password_history_user_id`` (v040), read newest first and
pruned to the configured depth (a handful of rows per user); plan-tested in
``tests/unit/auth/test_auth_account_query_plans.py``. It lives in ``app.auth`` because ``app.auth``
may not import ``app.services`` (the layers contract in ``pyproject.toml``). None of these commit.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.password_history import PasswordHistory


def recent_entries(db: Session, user_id: int, limit: int) -> list[PasswordHistory]:
    """The user's newest ``limit`` history rows, newest first (``id`` breaks ties)."""
    return (
        db.query(PasswordHistory)
        .filter(PasswordHistory.user_id == user_id)
        .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
        .limit(limit)
        .all()
    )


def recent_ids(db: Session, user_id: int, limit: int) -> list[int]:
    """The ids of the user's newest ``limit`` history rows, in the order of :func:`recent_entries`."""
    rows = (
        db.query(PasswordHistory.id)
        .filter(PasswordHistory.user_id == user_id)
        .order_by(PasswordHistory.created_at.desc(), PasswordHistory.id.desc())
        .limit(limit)
        .all()
    )
    return [row.id for row in rows]


def delete_all_but(db: Session, user_id: int, keep_ids: list[int]) -> int:
    """Delete the user's history rows whose id is not in ``keep_ids``; the number deleted."""
    return (
        db.query(PasswordHistory)
        .filter(PasswordHistory.user_id == user_id, ~PasswordHistory.id.in_(keep_ids))
        .delete(synchronize_session=False)
    )
