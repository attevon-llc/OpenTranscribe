"""Per-user LLM spend for the admin (issue #790).

Per-user LLM spend for the admin (issue #790): tokens from the enforcement counters, dollars
estimated from ``usage_event``.

Tokens come from ``llm_token_budget`` (the numbers a limit is enforced against): today's
``user_day`` row, and the sum of the user's ``user_day`` rows this UTC month. Counters are only
written while a limit is set (unlimited is the default), so a UTC day with no counter row falls
back to the sum of that user's token events for the day, as ``llm_budget.status_for`` does. The estimate comes
from ``usage_event`` token events of the month, grouped in SQL by user, provider, model and
locality and priced with :func:`app.services.chat.pricing.estimate_cost_usd`. A group with no
known price makes that user's figure incomplete (``cost_incomplete``) instead of a confident
$0. Only counts and money are returned: no conversation, file or prompt identifiers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy.orm import Session

from app.services.chat.pricing import estimate_cost_usd
from app.services.llm import llm_spend_queries as queries
from app.services.llm.llm_budget import TOKEN_EVENT_TYPES
from app.services.llm.llm_budget import period_bounds
from app.services.llm.llm_budget import periods

_PLACEHOLDER_UUID = UUID(int=0)  # replaced when the user rows are loaded


@dataclass
class UserSpend:
    """One user's standing; ``estimated_cost_usd`` is ``None`` until something priced is seen."""

    user_uuid: UUID
    email: str
    full_name: str | None
    tokens_today: int = 0
    tokens_this_month: int = 0
    estimated_cost_usd: float | None = None
    cost_incomplete: bool = False


def per_user_spend(db: Session, now: datetime) -> list[UserSpend]:
    """Every user with LLM activity this month, heaviest first."""
    day, month = periods(now)
    month_start, month_end = period_bounds("instance_month", now)

    rows: dict[int, UserSpend] = {}

    def entry(user_id: int) -> UserSpend:
        if user_id not in rows:
            rows[user_id] = UserSpend(user_uuid=_PLACEHOLDER_UUID, email="", full_name=None)
        return rows[user_id]

    counters = queries.user_day_counters(db, month)
    per_day: dict[tuple[int, str], int] = {(int(u), p): int(used) for u, p, used in counters}

    event_days = queries.event_day_totals(db, TOKEN_EVENT_TYPES, month_start, month_end)
    for user_id, period, total in event_days:
        per_day.setdefault((int(user_id), period), int(total))

    for (user_id, period), used in per_day.items():
        spend = entry(user_id)
        spend.tokens_this_month += used
        if period == day:
            spend.tokens_today += used

    groups = queries.usage_groups(db, TOKEN_EVENT_TYPES, month_start, month_end)
    for (
        user_id,
        provider,
        model,
        local,
        prompt,
        completion,
        cache_read,
        cache_write,
        long,
    ) in groups:
        spend = entry(int(user_id))
        cost = estimate_cost_usd(
            provider=provider or "unknown",
            model=model or "unknown",
            prompt_tokens=int(prompt),
            completion_tokens=int(completion),
            cache_read_tokens=int(cache_read),
            cache_write_tokens=int(cache_write),
            local=local,
            long_prompt=bool(long),
        )
        if cost is None:
            spend.cost_incomplete = True
        else:
            spend.estimated_cost_usd = float((spend.estimated_cost_usd or 0) + float(cost))

    for user in queries.users_by_ids(db, list(rows)):
        rows[user.id].user_uuid = user.uuid
        rows[user.id].email = str(user.email)
        rows[user.id].full_name = user.full_name
    return sorted(rows.values(), key=lambda s: (-s.tokens_this_month, str(s.user_uuid)))
