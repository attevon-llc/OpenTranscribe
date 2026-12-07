"""What a connection card shows beyond its settings: egress, health, tasks, 30-day usage.

Built for a whole page of connections at once (plan sections 9.5-9.7): the tasks and the usage
are one grouped query each however many connections there are, so the list endpoint never runs a
query per card. Nothing here reaches a provider.

**Egress is computed here, never by the client.** ``redaction.llm_guard.is_local_provider`` is the
ONE authority on locality (it may resolve a host name and fails closed); the badge only reports
its answer.

**Usage is the viewer's own.** A connection shared inside a tenant is used by several people; each
sees the tokens they spent through it, not anybody else's.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Literal

from sqlalchemy.orm import Session

from app.models.user_llm_settings import UserLLMSettings
from app.services.chat.pricing import estimate_cost_usd
from app.services.llm_connection_health import ConnectionHealth
from app.services.llm_connection_health import health_of
from app.services.llm_connection_usage_queries import usage_groups_by_config
from app.services.llm_task_queries import tasks_using_configs
from app.services.redaction.llm_guard import is_local_provider

Egress = Literal["local", "remote"]

#: The window the card reports (plan section 7.3).
USAGE_WINDOW = timedelta(days=30)


def egress_of(provider: str | None, base_url: str | None) -> Egress:
    """``local`` when the model runs on this deployment (``is_local_provider``), else ``remote``."""
    config = SimpleNamespace(provider=provider, base_url=base_url)
    return "local" if is_local_provider(config) else "remote"


def _as_float(value: Decimal | None) -> float | None:
    return None if value is None else float(value)


@dataclass(frozen=True)
class ConnectionView:
    """The derived facts of one stored connection, for one viewer."""

    egress: Egress
    health: ConnectionHealth
    tasks: tuple[str, ...]
    tokens_30d: int
    #: ``None`` when nothing was used or any group is unpriced: a confident $0.00 is a worse
    #: answer than an honest blank (``chat/pricing.py``).
    estimated_cost_usd_30d: float | None


def build_views(
    db: Session,
    viewer_id: int,
    configs: Sequence[UserLLMSettings],
    *,
    now: datetime | None = None,
) -> dict[int, ConnectionView]:
    """The view of every connection in ``configs`` for ``viewer_id``: two queries in all."""
    if not configs:
        return {}
    ids = [int(c.id) for c in configs]
    tasks = tasks_using_configs(db, viewer_id, ids)
    since = (now or datetime.now(UTC)) - USAGE_WINDOW
    tokens: dict[int, int] = {}
    cost: dict[int, Decimal | None] = {}
    for group in usage_groups_by_config(db, ids, viewer_id, since):
        tokens[group.config_id] = tokens.get(group.config_id, 0) + group.total_tokens
        priced = estimate_cost_usd(
            provider=group.provider or "unknown",
            model=group.model or "unknown",
            prompt_tokens=group.prompt_tokens,
            completion_tokens=group.completion_tokens,
            cache_read_tokens=group.cache_read_tokens,
            cache_write_tokens=group.cache_write_tokens,
            local=group.local,
            long_prompt=group.long_prompt,
        )
        known = cost.get(group.config_id, Decimal(0))
        cost[group.config_id] = None if priced is None or known is None else known + priced
    return {
        int(c.id): ConnectionView(
            egress=egress_of(c.provider, c.base_url),
            health=health_of(c.last_used_at, c.last_error_at, c.last_error_code),
            tasks=tuple(tasks.get(int(c.id), ())),
            tokens_30d=tokens.get(int(c.id), 0),
            estimated_cost_usd_30d=_as_float(cost.get(int(c.id))),
        )
        for c in configs
    }
