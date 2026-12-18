"""Statements behind the backup services: who receives the backup alerts.

Every function takes the caller's ``Session`` first; none commits.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.models.user import User


def admin_user_ids(db: Session) -> list[int]:
    """Ids of all admin and super_admin users, the recipients of backup alerts."""
    rows = db.query(User.id).filter(User.role.in_(("admin", "super_admin"))).all()
    return [row[0] for row in rows]
