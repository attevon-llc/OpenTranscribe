"""Refresh-token rows and the session policy the session-cap and session-ceiling suites seed."""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.auth.auth_config_service import AuthConfigService
from app.models.refresh_token import RefreshToken
from app.models.user import User


def save_session_config(db: Session, user: User, **config: Any) -> None:
    """Write the ``session`` auth-config category the way the admin endpoint does."""
    AuthConfigService.bulk_update_category(
        db=db, category="session", config_dict=config, user_id=user.id
    )


def seed_session(db: Session, user: User, **overrides: Any) -> RefreshToken:
    """A live refresh-token row for ``user``; ``overrides`` replaces any column.

    For tests that care about the SET of rows a statement operates over, not about producing a
    real signed JWT.
    """
    now = datetime.now(UTC)
    attrs: dict[str, Any] = {
        "user_id": user.id,
        "token_hash": f"hash-{uuid.uuid4().hex}",
        "jti": str(uuid.uuid4()),
        "expires_at": now + timedelta(days=7),
        "revoked_at": None,
        "created_at": now,
        "last_activity_at": now,
        "absolute_expires_at": now + timedelta(hours=8),
        "user_agent": "pytest",
        "ip_address": "127.0.0.1",
    }
    attrs.update(overrides)
    row = RefreshToken(**attrs)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def active_count(db: Session, user: User) -> int:
    """How many of ``user``'s sessions are not revoked."""
    return (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .count()
    )


def active_jtis(db: Session, user: User) -> set[str]:
    """The ``jti`` of every one of ``user``'s sessions that is not revoked."""
    rows = (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .all()
    )
    return {str(r.jti) for r in rows}
