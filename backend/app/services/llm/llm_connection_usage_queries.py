"""Token usage per LLM connection over a window (``usage_event.llm_config_id``, v492).

One grouped statement for every connection a page shows (never one per card). Served by the
partial index ``ix_usage_event_llm_config_time (llm_config_id, created_at) WHERE llm_config_id
IS NOT NULL``. Only the viewer's OWN events are summed: a connection shared inside a tenant is
used by several people, and one person's token counts are not another's to read.

The grouping mirrors ``llm_spend_report`` (provider, model, locality, long-prompt tier) so each
group can be priced with ``chat.pricing.estimate_cost_usd``; the expressions are shared with it.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Boolean
from sqlalchemy import cast
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.usage_event import UsageEvent
from app.services.llm.llm_budget import TOKEN_EVENT_TYPES
from app.services.llm.llm_spend_queries import LONG_PROMPT_EVENT
from app.services.llm.llm_spend_queries import meta_tokens


@dataclass(frozen=True)
class ConnectionUsageGroup:
    """The viewer's tokens through one connection for one (provider, model, locality) group."""

    config_id: int
    provider: str | None
    model: str | None
    local: bool | None
    long_prompt: bool
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


def usage_groups_by_config(
    db: Session, config_ids: Collection[int], user_id: int, since: datetime
) -> list[ConnectionUsageGroup]:
    """The viewer's token usage since ``since`` through each of ``config_ids``, grouped for pricing."""
    if not config_ids:
        return []
    meta = UsageEvent.event_metadata
    rows = (
        db.query(
            UsageEvent.llm_config_id,
            meta["provider"].astext,
            meta["model"].astext,
            cast(meta["local"].astext, Boolean),
            LONG_PROMPT_EVENT,
            func.coalesce(func.sum(UsageEvent.quantity), 0),
            meta_tokens("prompt_tokens"),
            meta_tokens("completion_tokens"),
            meta_tokens("cache_read_tokens"),
            meta_tokens("cache_write_tokens"),
        )
        .filter(
            UsageEvent.llm_config_id.in_(list(config_ids)),
            UsageEvent.user_id == user_id,
            UsageEvent.event_type.in_(TOKEN_EVENT_TYPES),
            UsageEvent.created_at >= since,
        )
        .group_by(
            UsageEvent.llm_config_id,
            meta["provider"].astext,
            meta["model"].astext,
            cast(meta["local"].astext, Boolean),
            LONG_PROMPT_EVENT,
        )
        .all()
    )
    return [
        ConnectionUsageGroup(
            config_id=int(config_id),
            provider=provider,
            model=model,
            local=local,
            long_prompt=bool(long_prompt),
            total_tokens=int(total),
            prompt_tokens=int(prompt),
            completion_tokens=int(completion),
            cache_read_tokens=int(cache_read),
            cache_write_tokens=int(cache_write),
        )
        for (
            config_id,
            provider,
            model,
            local,
            long_prompt,
            total,
            prompt,
            completion,
            cache_read,
            cache_write,
        ) in rows
    ]
