"""Every statement over ``refresh_token`` (a session IS one) and the session-mint user lock.

The refresh-token lifecycle (``auth/refresh_tokens.py``, ``auth/token_service.py``), the
concurrent-session ceiling (``auth/session_ceiling.py``), the sign-in cap check and the admin
session list all read and write sessions here, in the repository layer, so every statement is
plan-tested (``tests/unit/auth/test_auth_query_plans.py``). It lives in ``app.auth`` because
``app.auth`` may not import ``app.services`` (the layers contract in ``pyproject.toml``).

A user's live sessions are found through ``idx_refresh_token_active``
(``(user_id, expires_at) WHERE revoked_at IS NULL``, v040/v200): rotation leaves hundreds of
revoked rows per device until they expire, and the plain ``user_id`` index would read them all.
None of these commit; the callers own the transaction.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from typing import Any

from sqlalchemy import func
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models.refresh_token import RefreshToken
from app.models.user import User


def get_by_token_hash(db: Session, token_hash: str) -> RefreshToken | None:
    """The session row of a refresh token, by the token's hash (unique)."""
    return db.query(RefreshToken).filter(RefreshToken.token_hash == token_hash).first()


def get_by_jti(db: Session, jti: str) -> RefreshToken | None:
    """The session row of a refresh token, by its JWT id (unique)."""
    return db.query(RefreshToken).filter(RefreshToken.jti == jti).first()


def claim_unrevoked(db: Session, jti: str) -> int | None:
    """Revoke the session ``jti`` if it is still live; its id, or ``None`` when already spent.

    ONE conditional UPDATE (PostgreSQL docs, "Read Committed Isolation Level"): a concurrent
    claim of the same token blocks on the row lock, re-evaluates ``revoked_at IS NULL`` against
    the committed row, and matches nothing.
    """
    row = db.execute(
        update(RefreshToken)
        .where(RefreshToken.jti == jti, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .returning(RefreshToken.id)
    ).first()
    return int(row[0]) if row else None


def revoke_live_family(
    db: Session, user_id: int, absolute_expires_at: datetime | None
) -> list[tuple[str, datetime]]:
    """Revoke the user's live sessions sharing ``absolute_expires_at`` (every live one if None).

    Rotation carries the ceiling forward unchanged, so the rows of one session share it exactly.
    Returns ``(jti, expires_at)`` of each row revoked.
    """
    conditions = [RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)]
    if absolute_expires_at is not None:
        conditions.append(RefreshToken.absolute_expires_at == absolute_expires_at)
    rows = db.execute(
        update(RefreshToken)
        .where(*conditions)
        .values(revoked_at=func.now())
        .returning(RefreshToken.jti, RefreshToken.expires_at)
    ).all()
    return [(str(jti), expires_at) for jti, expires_at in rows]


def live_tokens(db: Session, user_id: int) -> list[RefreshToken]:
    """Every unrevoked session row of the user, expired or not (what a bulk revoke flips)."""
    return (
        db.query(RefreshToken)
        .filter(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .all()
    )


def list_active_sessions(db: Session, user_id: int) -> list[RefreshToken]:
    """The account's unrevoked, unexpired sessions, newest first."""
    return (
        db.query(RefreshToken)
        .filter(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > datetime.now(UTC),
        )
        .order_by(RefreshToken.created_at.desc())
        .all()
    )


def lock_active_sessions(db: Session, user_id: int) -> list[RefreshToken]:
    """The account's active sessions, row-locked (``FOR UPDATE``) until the transaction ends.

    Locks rows rather than counting, because ``FOR UPDATE`` cannot be applied to an aggregate.
    """
    stmt = (
        select(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > datetime.now(UTC),
        )
        .with_for_update()
    )
    return list(db.execute(stmt).scalars().all())


#: Keep the newest ``:limit`` active sessions, revoke the rest (at most ``:batch_limit``;
#: ``LIMIT NULL`` is no limit). ``id DESC`` breaks ``created_at`` ties (transaction start time)
#: so the row just inserted is never the one evicted. See ``session_ceiling``.
_REVOKE_BEYOND_NEWEST = text(
    """
    UPDATE refresh_token
       SET revoked_at = now()
     WHERE revoked_at IS NULL
       AND id IN (
           SELECT id
             FROM (
                   SELECT id,
                          row_number() OVER (ORDER BY created_at DESC, id DESC) AS newest_rank
                     FROM refresh_token
                    WHERE user_id = :user_id
                      AND revoked_at IS NULL
                      AND expires_at > now()
                  ) AS ranked
            WHERE newest_rank > :limit
            ORDER BY newest_rank
            LIMIT :batch_limit
       )
    RETURNING jti
    """
)


def revoke_beyond_newest(
    db: Session, user_id: int, limit: int, batch_limit: int | None
) -> list[Any]:
    """Revoke every active session of the user beyond the newest ``limit``; their JTIs."""
    result = db.execute(
        _REVOKE_BEYOND_NEWEST,
        {"user_id": user_id, "limit": limit, "batch_limit": batch_limit},
    )
    return [row[0] for row in result.fetchall()]


def delete_expired(db: Session, before: datetime) -> int:
    """Delete every session row that expired before ``before``; how many."""
    deleted = (
        db.query(RefreshToken)
        .filter(RefreshToken.expires_at < before)
        .delete(synchronize_session=False)
    )
    return int(deleted)


def lock_user_row(db: Session, user_id: int) -> None:
    """Hold the user's row lock until the transaction ends (serialises session mints)."""
    db.execute(select(User.id).where(User.id == user_id).with_for_update())


def user_uuid(db: Session, user_id: int) -> str | None:
    """The account's uuid (the key of its access-token revocation epoch), or ``None``."""
    row = db.query(User.uuid).filter(User.id == user_id).first()
    return str(row[0]) if row else None


def any_session_of_user_uuid(db: Session, user_uuid: str) -> RefreshToken | None:
    """One session row of the account with this uuid, spent or live; ``None`` when it has none."""
    return (
        db.query(RefreshToken)
        .join(User, User.id == RefreshToken.user_id)
        .filter(User.uuid == user_uuid)
        .first()
    )


def live_session_of_user_uuid(db: Session, user_uuid: str, now: datetime) -> RefreshToken | None:
    """One unrevoked, unexpired session of the account with this uuid, or ``None``."""
    return (
        db.query(RefreshToken)
        .join(User, User.id == RefreshToken.user_id)
        .filter(
            User.uuid == user_uuid,
            RefreshToken.revoked_at.is_(None),
            RefreshToken.expires_at > now,
        )
        .first()
    )
