"""SQL of the LLM token limits (:mod:`app.services.llm.llm_budget`): ``llm_token_budget`` counters.

A counter row is addressed by ``(scope, subject, period)`` where ``subject`` is the user id, or 0
for the instance (the table's unique key is ``(scope, COALESCE(user_id, 0), period)``). Every
function takes the session first and never commits: the reservation's transaction is the caller's.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

_ENSURE_SQL = text(
    """
    INSERT INTO llm_token_budget (scope, user_id, period, used)
    SELECT :scope, :user_id, :period, COALESCE(SUM(quantity), 0)::bigint
      FROM usage_event
     WHERE event_type = ANY(:types)
       AND created_at >= :start AND created_at < :end
       AND (CAST(:user_id AS INTEGER) IS NULL OR user_id = :user_id)
    ON CONFLICT (scope, (COALESCE(user_id, 0)), period) DO NOTHING
    """
)

_TAKE_SQL = text(
    """
    UPDATE llm_token_budget
       SET used = used + :amount, updated_at = now()
     WHERE scope = :scope AND COALESCE(user_id, 0) = :subject AND period = :period
       AND (:limit = 0 OR used + :amount <= :limit)
    RETURNING used
    """
)

_USED_SQL = text(
    """
    SELECT used FROM llm_token_budget
     WHERE scope = :scope AND COALESCE(user_id, 0) = :subject AND period = :period
    """
)

_ADJUST_SQL = text(
    """
    UPDATE llm_token_budget
       SET used = GREATEST(0, used + :delta), updated_at = now()
     WHERE scope = :scope AND COALESCE(user_id, 0) = :subject AND period = :period
    """
)

_EVENTS_SUM_SQL = text(
    """
    SELECT COALESCE(SUM(quantity), 0)::bigint FROM usage_event
     WHERE event_type = ANY(:types) AND created_at >= :start AND created_at < :end
       AND (CAST(:user_id AS INTEGER) IS NULL OR user_id = :user_id)
    """
)


def ensure_counter(
    db: Session,
    scope: str,
    user_id: int | None,
    period: str,
    event_types: Sequence[str],
    start: datetime,
    end: datetime,
) -> None:
    """Create the counter if missing, seeded with the token events of ``[start, end)``."""
    db.execute(
        _ENSURE_SQL,
        {
            "scope": scope,
            "user_id": user_id,
            "period": period,
            "types": list(event_types),
            "start": start,
            "end": end,
        },
    )


def take(db: Session, scope: str, subject: int, period: str, amount: int, limit: int) -> int | None:
    """Add ``amount`` when it fits under ``limit`` (0 = none); the new total, or ``None``."""
    row = db.execute(
        _TAKE_SQL,
        {"scope": scope, "subject": subject, "period": period, "amount": amount, "limit": limit},
    ).first()
    return None if row is None else int(row[0])


def counter_used(db: Session, scope: str, subject: int, period: str) -> int | None:
    """The counter's ``used`` tokens, ``None`` when the counter row does not exist yet."""
    row = db.execute(_USED_SQL, {"scope": scope, "subject": subject, "period": period}).first()
    return None if row is None else int(row[0])


def adjust(db: Session, scope: str, subject: int, period: str | None, delta: int) -> None:
    """Move the counter by ``delta`` tokens (never below 0); a ``None`` period matches no row."""
    db.execute(_ADJUST_SQL, {"scope": scope, "subject": subject, "period": period, "delta": delta})


def events_sum(
    db: Session, event_types: Sequence[str], start: datetime, end: datetime, user_id: int | None
) -> int:
    """Tokens the usage events of ``[start, end)`` hold (one user's, or everyone's for ``None``)."""
    row = db.execute(
        _EVENTS_SUM_SQL,
        {"types": list(event_types), "start": start, "end": end, "user_id": user_id},
    ).first()
    return 0 if row is None else int(row[0])
