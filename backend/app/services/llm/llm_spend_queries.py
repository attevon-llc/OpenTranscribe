"""SQL of the LLM spend views: the month's token counters and ``usage_event`` token groups.

Shared by :mod:`app.services.llm.llm_spend_report` (per user) and
:mod:`app.services.llm.llm_connection_usage_queries` (per connection), so the two group
the same way. Every function takes the session first and never commits.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import ColumnElement
from sqlalchemy import Row
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.llm_token_budget import SCOPE_USER_DAY
from app.models.llm_token_budget import LLMTokenBudget
from app.models.usage_event import UsageEvent
from app.models.user import User
from app.services.chat.pricing import LONG_PROMPT_TOKENS


def event_tokens(key: str) -> ColumnElement[int]:
    """One event's token count under ``event_metadata[key]``, 0 when absent."""
    return func.coalesce(cast(UsageEvent.event_metadata[key].astext, BigInteger), 0)


def meta_tokens(key: str) -> ColumnElement[int]:
    """The SUM of :func:`event_tokens` over a group of events."""
    return func.coalesce(func.sum(event_tokens(key)), 0)


#: Whether ONE event's prompt (uncached input plus cache reads and writes) is long. The
#: long-prompt tier is per request, so the month is grouped by it rather than letting a sum
#: of short requests cross the line.
LONG_PROMPT_EVENT = (
    event_tokens("prompt_tokens")
    + event_tokens("cache_read_tokens")
    + event_tokens("cache_write_tokens")
) > LONG_PROMPT_TOKENS


def user_day_counters(db: Session, month: str) -> list[Row[Any]]:
    """``(user_id, period, used)`` of every ``user_day`` budget counter of the UTC month ``YYYY-MM``."""
    return list(
        db.query(LLMTokenBudget.user_id, LLMTokenBudget.period, LLMTokenBudget.used)
        .filter(
            LLMTokenBudget.scope == SCOPE_USER_DAY,
            LLMTokenBudget.period.like(f"{month}-%"),
        )
        .all()
    )


def event_day_totals(
    db: Session, event_types: Collection[str], start: datetime, end: datetime
) -> list[Row[Any]]:
    """``(user_id, UTC day, summed quantity)`` of the token events in ``[start, end)``."""
    event_day = func.to_char(func.timezone("UTC", UsageEvent.created_at), "YYYY-MM-DD")
    return list(
        db.query(UsageEvent.user_id, event_day, func.coalesce(func.sum(UsageEvent.quantity), 0))
        .filter(
            UsageEvent.user_id.isnot(None),
            UsageEvent.event_type.in_(event_types),
            UsageEvent.created_at >= start,
            UsageEvent.created_at < end,
        )
        .group_by(UsageEvent.user_id, event_day)
        .all()
    )


def usage_groups(
    db: Session, event_types: Collection[str], start: datetime, end: datetime
) -> list[Row[Any]]:
    """Token sums per user, provider, model, locality and long-prompt tier in ``[start, end)``."""
    meta = UsageEvent.event_metadata
    return list(
        db.query(
            UsageEvent.user_id,
            meta["provider"].astext,
            meta["model"].astext,
            cast(meta["local"].astext, Boolean),
            meta_tokens("prompt_tokens"),
            meta_tokens("completion_tokens"),
            meta_tokens("cache_read_tokens"),
            meta_tokens("cache_write_tokens"),
            LONG_PROMPT_EVENT,
        )
        .filter(
            UsageEvent.user_id.isnot(None),
            UsageEvent.event_type.in_(event_types),
            UsageEvent.created_at >= start,
            UsageEvent.created_at < end,
        )
        .group_by(
            UsageEvent.user_id,
            meta["provider"].astext,
            meta["model"].astext,
            cast(meta["local"].astext, Boolean),
            LONG_PROMPT_EVENT,
        )
        .all()
    )


def users_by_ids(db: Session, user_ids: Collection[int]) -> list[User]:
    """The user rows with these ids, one statement (none for an empty collection)."""
    if not user_ids:
        return []
    return db.query(User).filter(User.id.in_(list(user_ids))).all()
